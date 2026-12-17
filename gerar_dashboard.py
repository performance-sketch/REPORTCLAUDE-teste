#!/usr/bin/env python3
"""
gerar_dashboard.py — Vertical Rio Marketing Dashboard
Busca dados ao vivo de Meta Ads e Rezdy e gera index.html.
Execute: python gerar_dashboard.py

Credenciais: defina META_TOKEN e REZDY_KEY no arquivo .env
             (mesmo diretório) ou como variáveis de ambiente.
             Exemplo de .env:  META_TOKEN=EAASW...
"""

import json
import os
import pathlib
import re
import time
import requests
from datetime import datetime, timedelta

import sys
sys.path.insert(0, str(pathlib.Path(__file__).parent / "scripts"))
import log_seguro  # noqa: E402 — esconde tokens em tudo que é impresso (logs públicos)
log_seguro.ativar()
from collections import defaultdict

# ─── Carrega .env se existir ──────────────────────────────────────────────────
def _load_env():
    env_path = pathlib.Path(__file__).parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
_load_env()

# ─── Credenciais ──────────────────────────────────────────────────────────────
META_TOKEN      = os.environ.get("META_TOKEN", "")   # opcional: sem token → modo --rezdy-only
META_ACCOUNT    = os.environ.get("META_ACCOUNT", "act_2613909812239242")
META_BASE       = "https://graph.facebook.com/v19.0"
META_APP_SECRET = os.environ.get("META_APP_SECRET", "")
REZDY_KEY       = os.environ["REZDY_KEY"]
REZDY_BASE      = "https://api.rezdy.com/v1"
ARQUIVO_HTML    = "index.html"
IG_ACCOUNT_ID   = "17841404363695690"
ANNOTATIONS_FILE = pathlib.Path(__file__).parent / "data" / "annotations.json"


def carregar_annotations():
    """Marcadores manuais (data + comentário) para os gráficos diários da Rezdy."""
    try:
        annotations = json.loads(ANNOTATIONS_FILE.read_text(encoding="utf-8"))
        return sorted(annotations, key=lambda a: a.get("date", ""))
    except Exception:
        return []

# ─── HTTP com retry exponencial ───────────────────────────────────────────────
def _sem_credenciais(texto):
    """Esconde tokens e chaves em mensagens de erro: os logs do GitHub Actions deste repositório são públicos."""
    return re.sub(r"(access_token|apiKey|appsecret_proof|client_secret|input_token)=[^&\s'\"]+", r"\1=***", str(texto))


def _req(url, params=None, timeout=20, retries=3):
    """GET com retry exponencial — 1s, 2s, 4s entre tentativas."""
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            if attempt < retries - 1:
                wait = 2 ** attempt
                print(f"       [retry {attempt+1}/{retries-1}] {type(e).__name__} — aguardando {wait}s...")
                time.sleep(wait)
            else:
                # A mensagem original traz a URL completa, com o token na query string
                raise type(e)(_sem_credenciais(e)) from None


# ─── Meta Ads ─────────────────────────────────────────────────────────────────
def meta_get(endpoint, params=None):
    p = {"access_token": META_TOKEN, **(params or {})}
    r = _req(f"{META_BASE}/{endpoint}", params=p, timeout=20)
    return r.json()


def _paginar(resp):
    dados = list(resp.get("data", []))
    while resp.get("paging", {}).get("next"):
        resp = _req(resp["paging"]["next"], timeout=20).json()
        dados.extend(resp.get("data", []))
    return dados


def _extrair_acoes(actions):
    """Separa todas as action types de mensagens para permitir análise granular."""
    out = {
        "conexoes":        0,   # total_messaging_connection
        "first_reply":     0,   # messaging_first_reply
        "conversas":       0,   # conversation_started_7d  ← mensagens iniciadas
        "bloqueios":       0,   # messaging_block
        "adicao_carrinho": 0,   # add_to_cart / omni_add_to_cart
        "compras":         0,
        "valor_compras":   0.0,
    }
    for a in (actions or []):
        at = a.get("action_type", "")
        v  = float(a.get("value", 0) or 0)
        if "total_messaging_connection" in at:
            out["conexoes"] += int(v)
        elif "messaging_first_reply" in at:
            out["first_reply"] += int(v)
        elif "conversation_started" in at:
            out["conversas"] += int(v)
        elif "messaging_block" in at:
            out["bloqueios"] += int(v)
        elif at == "omni_add_to_cart":
            out["adicao_carrinho"] += int(v)
        elif at in ("purchase", "omni_purchase", "offsite_conversion.fb_pixel_purchase"):
            out["compras"]       += int(v)
            out["valor_compras"] += v
    return out


def buscar_meta_periodo(preset):
    fields = "spend,impressions,clicks,reach,cpc,ctr,cpm,actions"
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level": "account", "fields": fields, "date_preset": preset, "limit": 1,
    })
    row  = (resp.get("data") or [{}])[0]
    spend  = float(row.get("spend", 0) or 0)
    impr   = int(row.get("impressions", 0) or 0)
    clicks = int(row.get("clicks", 0) or 0)
    acoes  = _extrair_acoes(row.get("actions"))
    return {
        "gasto":       round(spend, 2),
        "impressoes":  impr,
        "cliques":     clicks,
        "alcance":     int(row.get("reach", 0) or 0),
        "ctr":         round(float(row.get("ctr", 0) or 0), 2),
        "cpc":         round(float(row.get("cpc", 0) or 0), 2) if row.get("cpc") else round(spend/clicks, 2) if clicks else 0,
        "cpm":         round(float(row.get("cpm", 0) or 0), 2),
        "conexoes":    acoes["conexoes"],
        "first_reply": acoes["first_reply"],
        "conversas":   acoes["conversas"],
        "bloqueios":   acoes["bloqueios"],
        "compras_meta":acoes["compras"],
        "roas":        round(acoes["valor_compras"] / spend, 2) if spend else 0,
    }


def buscar_meta_campanhas(preset="last_30d"):
    fields = "campaign_name,campaign_id,spend,impressions,clicks,ctr,cpc,reach,actions"
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level": "campaign", "fields": fields, "date_preset": preset, "limit": 100,
    })
    dados = _paginar(resp)
    resultado = []
    for c in dados:
        spend = float(c.get("spend", 0) or 0)
        acoes = _extrair_acoes(c.get("actions"))
        resultado.append({
            "nome":        c.get("campaign_name", "?"),
            "id":          c.get("campaign_id", ""),
            "gasto":       round(spend, 2),
            "impressoes":  int(c.get("impressions", 0) or 0),
            "cliques":     int(c.get("clicks", 0) or 0),
            "ctr":         round(float(c.get("ctr", 0) or 0), 2),
            "cpc":         round(float(c.get("cpc", 0) or 0), 2) if c.get("cpc") else 0,
            "alcance":     int(c.get("reach", 0) or 0),
            "conexoes":              acoes["conexoes"],
            "first_reply":           acoes["first_reply"],
            "conversas":             acoes["conversas"],
            "adicao_carrinho":       acoes["adicao_carrinho"],
            "custo_por_msg":         round(spend / acoes["conversas"],       2) if acoes["conversas"]       else 0,
            "custo_por_carrinho":    round(spend / acoes["adicao_carrinho"], 2) if acoes["adicao_carrinho"] else 0,
        })
    resultado.sort(key=lambda x: x["gasto"], reverse=True)
    return resultado


def buscar_meta_criativos(preset="last_30d"):
    fields = "ad_id,ad_name,campaign_name,campaign_id,spend,impressions,clicks,ctr,cpc,actions"
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level": "ad", "fields": fields, "date_preset": preset, "limit": 500,
    })
    dados = _paginar(resp)
    resultado = []
    for a in dados:
        spend = float(a.get("spend", 0) or 0)
        if spend < 1.0:
            continue
        acoes  = _extrair_acoes(a.get("actions"))
        cliques = int(a.get("clicks", 0) or 0)
        resultado.append({
            "id":    a.get("ad_id", ""),
            "nome":  a.get("ad_name", "?"),
            "camp":  a.get("campaign_name", "?"),
            "gasto": round(spend, 2),
            "impr":  int(a.get("impressions", 0) or 0),
            "click": cliques,
            "ctr":   round(float(a.get("ctr", 0) or 0), 2),
            "cpc":   round(float(a.get("cpc", 0) or 0), 2) if a.get("cpc") else (round(spend / cliques, 2) if cliques else 0),
            "msg":   acoes["conversas"],
            "cart":  acoes["adicao_carrinho"],
        })
    resultado.sort(key=lambda x: x["gasto"], reverse=True)
    return resultado


def _buscar_insights_lote(media_list, token):
    """Busca insights (salvos, compartilhamentos, alcance, impressões) em batch de até 50 por vez."""
    resultado = {}
    if not media_list:
        return resultado
    tipos = {m["id"]: (m.get("media_product_type") or m.get("media_type") or "").upper() for m in media_list}
    ids   = [m["id"] for m in media_list if "id" in m]
    lote_size = 50
    for i in range(0, len(ids), lote_size):
        lote  = ids[i:i+lote_size]
        batch = []
        for mid in lote:
            t = tipos.get(mid, "")
            if t in ("REELS", "REEL", "VIDEO"):
                metrics = "plays,saved,shares,reach,impressions"
            else:
                metrics = "saved,shares,reach,impressions"
            batch.append({"method": "GET", "relative_url": f"{mid}/insights?metric={metrics}"})
        try:
            r = requests.post(
                META_BASE,
                data={"access_token": token, "batch": json.dumps(batch), "include_headers": "false"},
                timeout=30,
            )
            r.raise_for_status()
            for mid, res in zip(lote, r.json() or []):
                if not res or res.get("code") != 200:
                    continue
                body = json.loads(res.get("body", "{}"))
                m = {}
                for item in body.get("data", []):
                    name = item.get("name", "")
                    val  = item.get("value")
                    if val is None:
                        vals = item.get("values", [])
                        val  = vals[0].get("value", 0) if vals else 0
                    m[name] = val
                resultado[mid] = m
        except Exception as e:
            print(f"       AVISO insights batch [{i//lote_size+1}]: {e}")
    return resultado


def buscar_instagram_dados(ig_id=None, page_token=None, dias=180):
    """Busca perfil + posts + insights do Instagram Business Account via Graph API."""
    ig_id  = ig_id or IG_ACCOUNT_ID
    token  = page_token or META_TOKEN
    resultado = {"perfil": {}, "media": []}

    def _ig_get(path, extra_params=None):
        params = {"access_token": token, **(extra_params or {})}
        try:
            r = requests.get(f"{META_BASE}/{path}", params=params, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    # ── Perfil ────────────────────────────────────────────────────────────────
    r = _ig_get(ig_id, {"fields": "id,username,name,biography,followers_count,follows_count,media_count,profile_picture_url,website"})
    if isinstance(r, dict):
        resultado["perfil"] = r
    else:
        print(f"       AVISO Instagram: sem permissão instagram_basic — gere um token com essa permissão")
        return resultado

    # ── Mídia (posts 180d) ─────────────────────────────────────────────────────
    corte  = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d")
    posts  = []
    fields = "id,media_type,media_product_type,media_url,thumbnail_url,timestamp,caption,like_count,comments_count,permalink"
    r = _ig_get(f"{ig_id}/media", {"fields": fields, "limit": 50})
    while isinstance(r, dict):
        lote = r.get("data", [])
        posts.extend(lote)
        after = (r.get("paging") or {}).get("cursors", {}).get("after")
        if not after or not lote or (lote[-1].get("timestamp") or "")[:10] < corte:
            break
        r = _ig_get(f"{ig_id}/media", {"fields": fields, "limit": 50, "after": after})
    posts = [p for p in posts if (p.get("timestamp") or "")[:10] >= corte]

    # ── Insights por post (salvos, compartilhamentos, alcance, impressões) ────
    if posts:
        print(f"       Insights para {len(posts)} posts...")
        insights = _buscar_insights_lote(posts, token)
        for post in posts:
            post["insights"] = insights.get(post["id"], {})

    resultado["media"] = posts
    return resultado


def _links_do_criativo(cr):
    """URLs de destino declaradas no próprio criativo (link, carrossel, CTA ou Advantage+)."""
    out = []
    spec = cr.get("object_story_spec") or {}
    ld = spec.get("link_data") or {}
    out.append(ld.get("link"))
    out += [ch.get("link") for ch in ld.get("child_attachments") or []]
    for k in ("link_data", "video_data", "photo_data"):
        out.append((((spec.get(k) or {}).get("call_to_action") or {}).get("value") or {}).get("link"))
    out += [l.get("website_url") for l in (cr.get("asset_feed_spec") or {}).get("link_urls") or []]
    out.append(cr.get("link_url"))
    return [u for u in out if u]


def buscar_links_anuncios(ad_ids):
    """{ad_id: link de destino}. Anúncios feitos a partir de um post existente guardam o link
    no CTA do post, que só é lido com o token da página dona do post."""
    ids = sorted(ad_ids)
    links, posts = {}, {}
    for i in range(0, len(ids), 10):   # lotes maiores → "reduce the amount of data"
        resp = _req(META_BASE, params={"access_token": META_TOKEN, "ids": ",".join(ids[i:i+10]),
                                        "fields": "creative{object_story_spec,asset_feed_spec,link_url,effective_object_story_id}"}).json()
        for ad_id, ad in resp.items():
            cr = ad.get("creative") or {}
            urls = _links_do_criativo(cr)
            if urls:
                links[ad_id] = urls[0]
            elif cr.get("effective_object_story_id"):
                posts.setdefault(cr["effective_object_story_id"], []).append(ad_id)
    tokens = {p["id"]: p.get("access_token") for p in buscar_paginas()}
    por_pagina = {}
    for post in posts:
        por_pagina.setdefault(post.split("_")[0], []).append(post)
    for page_id, lista in por_pagina.items():
        token = tokens.get(page_id)
        if not token:
            continue
        for i in range(0, len(lista), 25):
            try:
                resp = _req(META_BASE, params={"access_token": token, "ids": ",".join(lista[i:i+25]), "fields": "call_to_action"}).json()
            except Exception as e:
                print(f"       AVISO links de posts da página {page_id}: {e}")
                continue
            for post, d in resp.items():
                link = ((d.get("call_to_action") or {}).get("value") or {}).get("link")
                if link:
                    for ad_id in posts[post]:
                        links[ad_id] = link
    return links


def buscar_meta_adsets_cupom(preset="last_30d"):
    """Retorna gasto dos conjuntos de anúncio com nome contendo 'carioquinha' ou 'voabrasil'."""
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level": "adset", "fields": "adset_name,spend", "date_preset": preset, "limit": 500,
    })
    dados = _paginar(resp)
    grupos = {"CARIOQUINHA": 0.0, "VOABRASIL": 0.0}
    for a in dados:
        nome  = (a.get("adset_name") or "").lower().replace(" ", "").replace("-", "")
        spend = float(a.get("spend", 0) or 0)
        if "carioquinha" in nome:
            grupos["CARIOQUINHA"] += spend
        if "voabrasil" in nome:
            grupos["VOABRASIL"] += spend
    return {k: round(v, 2) for k, v in grupos.items()}


def buscar_meta_diario(dias=90):
    hoje   = datetime.now()
    inicio = hoje - timedelta(days=dias - 1)
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level": "account",
        "fields": "spend,impressions,clicks,actions",
        "time_range": json.dumps({
            "since": inicio.strftime("%Y-%m-%d"),
            "until": hoje.strftime("%Y-%m-%d"),
        }),
        "time_increment": 1,
        "limit": 500,
    })
    dados = _paginar(resp)
    por_dia = {d.get("date_start", ""): d for d in dados}
    resultado = []
    for i in range(dias):
        data = (inicio + timedelta(days=i)).strftime("%Y-%m-%d")
        d    = por_dia.get(data, {})
        spend = float(d.get("spend", 0) or 0)
        acoes = _extrair_acoes(d.get("actions"))
        resultado.append({
            "data":       data,
            "gasto":      round(spend, 2),
            "impressoes": int(d.get("impressions", 0) or 0),
            "cliques":    int(d.get("clicks", 0) or 0),
            "conexoes":   acoes["conexoes"],
            "conversas":  acoes["conversas"],
        })
    return resultado


def buscar_meta_diario_campanhas(dias=90):
    hoje   = datetime.now()
    inicio = hoje - timedelta(days=dias - 1)
    resp = meta_get(f"{META_ACCOUNT}/insights", {
        "level":    "campaign",
        "fields":   "campaign_name,campaign_id,spend,impressions,clicks,actions",
        "time_range": json.dumps({
            "since": inicio.strftime("%Y-%m-%d"),
            "until": hoje.strftime("%Y-%m-%d"),
        }),
        "time_increment": 1,
        "limit": 500,
    })
    dados = _paginar(resp)
    camps = {}
    for d in dados:
        cid   = d.get("campaign_id", "")
        cname = d.get("campaign_name", "?")
        spend = float(d.get("spend", 0) or 0)
        if not spend:
            continue
        if cid not in camps:
            camps[cid] = {"id": cid, "nome": cname, "daily": {}}
        acoes = _extrair_acoes(d.get("actions"))
        camps[cid]["daily"][d.get("date_start", "")] = {
            "g": round(spend, 2),
            "i": int(d.get("impressions", 0) or 0),
            "c": int(d.get("clicks", 0) or 0),
            "m": acoes["conversas"],
            "a": acoes["adicao_carrinho"],
        }
    return list(camps.values())


# ─── Meta Orgânico ────────────────────────────────────────────────────────────
def buscar_paginas():
    """Auto-descobre páginas do Facebook e conta Instagram vinculada ao token."""
    try:
        resp = meta_get("me/accounts", {"fields": "id,name,access_token,instagram_business_account"})
        return resp.get("data", [])
    except Exception as e:
        print(f"       AVISO buscar_paginas: {e}")
        return []


def buscar_organico_facebook(page_id, page_token, dias=90):
    """Busca posts orgânicos da Page Facebook com insights e reações.
    Não usa o parâmetro 'since' (deprecado na v3.3+); filtra por data em Python."""
    hoje  = datetime.now()
    corte = (hoje - timedelta(days=dias)).strftime("%Y-%m-%d")
    resp  = requests.get(f"{META_BASE}/{page_id}/posts", params={
        "access_token": page_token,
        "fields": "id,message,story,created_time,type",
        "limit": 100,
    }, timeout=20)
    resp.raise_for_status()

    # Pagina até encontrar posts mais antigos que o corte
    todos = []
    data  = resp.json()
    while True:
        lote = data.get("data", [])
        for p in lote:
            if (p.get("created_time", "")[:10]) >= corte:
                todos.append(p)
        # Para se o último post do lote é mais antigo que o corte
        if not lote or lote[-1].get("created_time", "")[:10] < corte:
            break
        next_url = data.get("paging", {}).get("next")
        if not next_url:
            break
        data = requests.get(next_url, timeout=20).json()
    posts = todos

    avisos_emitidos = set()

    def _avisar_uma_vez(chave, msg):
        if chave not in avisos_emitidos:
            avisos_emitidos.add(chave)
            print(f"       AVISO {chave}: {msg}")

    resultado = []
    for post in posts:
        pid = post.get("id", "")
        try:
            ins_r = requests.get(f"{META_BASE}/{pid}/insights", params={
                "access_token": page_token,
                "metric": "post_impressions,post_reach,post_engaged_users,post_clicks",
            }, timeout=15).json()
            if "error" in ins_r:
                raise RuntimeError(ins_r["error"].get("message", ins_r["error"]))
            insights = {}
            for item in ins_r.get("data", []):
                vals = item.get("values") or [{}]
                insights[item["name"]] = int(vals[-1].get("value", 0) or 0)
        except Exception as e:
            _avisar_uma_vez("post insights (impressões/alcance)", e)
            insights = {}
        try:
            reacts_r = requests.get(f"{META_BASE}/{pid}", params={
                "access_token": page_token,
                "fields": "reactions.summary(true),comments.summary(true),shares",
            }, timeout=15).json()
            if "error" in reacts_r:
                raise RuntimeError(reacts_r["error"].get("message", reacts_r["error"]))
            curtidas        = reacts_r.get("reactions", {}).get("summary", {}).get("total_count", 0)
            comentarios     = reacts_r.get("comments", {}).get("summary", {}).get("total_count", 0)
            compartilhamentos = reacts_r.get("shares", {}).get("count", 0) if reacts_r.get("shares") else 0
        except Exception as e:
            _avisar_uma_vez("post reações (curtidas/comentários/shares)", e)
            curtidas = comentarios = compartilhamentos = 0

        resultado.append({
            "id":                pid,
            "tipo":              post.get("type", "status"),
            "plataforma":        "facebook",
            "mensagem":          (post.get("message") or post.get("story") or "")[:180],
            "criado_em":         post.get("created_time", "")[:10],
            "impressoes":        insights.get("post_impressions", 0),
            "alcance":           insights.get("post_reach", 0),
            "engajados":         insights.get("post_engaged_users", 0),
            "cliques":           insights.get("post_clicks", 0),
            "curtidas":          int(curtidas or 0),
            "comentarios":       int(comentarios or 0),
            "compartilhamentos": int(compartilhamentos or 0),
            "salvos":            0,
            "video_views":       0,
        })
    return resultado


def buscar_organico_instagram(ig_id, dias=90):
    """Busca posts orgânicos do Instagram Business Account.
    Usa apenas campos básicos (sem insights.metric) para evitar erro de permissão.
    Filtra por data em Python, sem o parâmetro 'since' (deprecado)."""
    corte = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d")
    resp  = requests.get(f"{META_BASE}/{ig_id}/media", params={
        "access_token": META_TOKEN,
        "fields": "id,caption,media_type,timestamp,like_count,comments_count",
        "limit": 50,
    }, timeout=20)
    resp.raise_for_status()

    todos = []
    data  = resp.json()
    while True:
        lote = data.get("data", [])
        for p in lote:
            if (p.get("timestamp", "")[:10]) >= corte:
                todos.append(p)
        if not lote or lote[-1].get("timestamp", "")[:10] < corte:
            break
        next_url = data.get("paging", {}).get("next")
        if not next_url:
            break
        data = requests.get(next_url, timeout=20).json()

    resultado = []
    for post in todos:
        resultado.append({
            "id":                post.get("id", ""),
            "tipo":              post.get("media_type", "IMAGE").lower(),
            "plataforma":        "instagram",
            "mensagem":          (post.get("caption") or "")[:180],
            "criado_em":         post.get("timestamp", "")[:10],
            "impressoes":        0,
            "alcance":           0,
            "curtidas":          int(post.get("like_count", 0) or 0),
            "comentarios":       int(post.get("comments_count", 0) or 0),
            "salvos":            0,
            "video_views":       0,
            "engajados":         0,
            "cliques":           0,
            "compartilhamentos": 0,
        })
    return resultado


def buscar_stories_instagram(ig_id):
    """Busca Stories atualmente ativas (postadas nas últimas 24h) do Instagram.
    A API da Meta só expõe stories ainda ativas — depois que expiram (24h),
    não há como recuperar histórico. Por isso este dado é sempre "do momento"."""
    try:
        resp = requests.get(f"{META_BASE}/{ig_id}/stories", params={
            "access_token": META_TOKEN,
            "fields": "id,media_type,timestamp",
        }, timeout=20)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"       AVISO Instagram stories: {e}")
        return []

    resultado = []
    for s in data.get("data", []):
        sid = s.get("id", "")
        alcance = respostas = 0
        try:
            ins_r = requests.get(f"{META_BASE}/{sid}/insights", params={
                "access_token": META_TOKEN,
                "metric": "reach,replies",
            }, timeout=15).json()
            if "error" in ins_r:
                raise RuntimeError(ins_r["error"].get("message", ins_r["error"]))
            vals = {item["name"]: (item.get("values") or [{}])[-1].get("value", 0)
                    for item in ins_r.get("data", [])}
            alcance   = int(vals.get("reach", 0) or 0)
            respostas = int(vals.get("replies", 0) or 0)
        except Exception:
            pass
        resultado.append({
            "id":                sid,
            "tipo":              "story",
            "plataforma":        "instagram",
            "mensagem":          "Story",
            "criado_em":         s.get("timestamp", "")[:10],
            "impressoes":        0,
            "alcance":           alcance,
            "curtidas":          0,
            "comentarios":       respostas,
            "salvos":            0,
            "video_views":       0,
            "engajados":         0,
            "cliques":           0,
            "compartilhamentos": 0,
        })
    return resultado


def buscar_stories_facebook(page_id, page_token):
    """Busca Stories atualmente ativas (últimas 24h) da Page do Facebook.
    Acesso a este endpoint é restrito pela Meta (nem todo app/token tem acesso) —
    falha aqui é esperada e não deve interromper o resto da coleta orgânica."""
    try:
        resp = requests.get(f"{META_BASE}/{page_id}/stories", params={
            "access_token": page_token,
            "fields": "id,created_time",
        }, timeout=20)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"       AVISO Facebook stories (endpoint restrito pela Meta): {e}")
        return []

    resultado = []
    for s in data.get("data", []):
        resultado.append({
            "id":                s.get("id", ""),
            "tipo":              "story",
            "plataforma":        "facebook",
            "mensagem":          "Story",
            "criado_em":         s.get("created_time", "")[:10],
            "impressoes":        0,
            "alcance":           0,
            "curtidas":          0,
            "comentarios":       0,
            "compartilhamentos": 0,
            "salvos":            0,
            "video_views":       0,
            "engajados":         0,
            "cliques":           0,
        })
    return resultado


# ─── Rezdy ────────────────────────────────────────────────────────────────────
def _utc_to_brt_date(dt_str):
    """Converte dateCreated (UTC ISO) para data em BRT (UTC-3)."""
    if not dt_str:
        return ""
    try:
        dt = datetime.strptime(dt_str[:19], "%Y-%m-%dT%H:%M:%S")
        return (dt - timedelta(hours=3)).strftime("%Y-%m-%d")
    except Exception:
        return dt_str[:10]


REZDY_DESDE = "2025-01-01"   # histórico do dashboard: do início do ano passado até hoje


def buscar_rezdy_reservas(desde=REZDY_DESDE, limite_total=60000):
    """
    O Rezdy devolve as reservas da mais nova para a mais antiga. Pagina até passar de `desde`
    (antes havia um teto fixo de 5.000 reservas, que cortava o histórico em poucos meses).
    Respeita o limite de ~100 requisições/minuto da API.
    """
    todas, offset = [], 0
    while offset < limite_total:
        resp = _req(f"{REZDY_BASE}/bookings", params={"apiKey": REZDY_KEY, "limit": 100, "offset": offset}, timeout=30)
        lote = resp.json().get("bookings", [])
        if not lote:
            break
        todas.extend(lote)
        mais_antiga = _utc_to_brt_date(lote[-1].get("dateCreated") or "")
        if len(lote) < 100 or (mais_antiga and mais_antiga < desde):
            break
        offset += 100
        time.sleep(0.7)
    return [b for b in todas if _utc_to_brt_date(b.get("dateCreated") or "") >= desde]


def pais_cliente(b):
    """(código ISO do país, origem). Origem "" = país informado na reserva;
    "t" = deduzido pelo DDI do telefone (reservas internas costumam vir sem país)."""
    cu = b.get("customer") or {}
    cc = (cu.get("countryCode") or "").strip().upper()
    if cc:
        return cc, ""
    tel = (cu.get("mobile") or cu.get("phone") or "").strip()
    if tel:
        try:
            import phonenumbers
            num = phonenumbers.parse(tel, "BR")   # sem "+": número nacional brasileiro
            reg = phonenumbers.region_code_for_number(num)
            if reg and reg != "ZZ":
                return reg.upper(), "t"
        except Exception:
            pass
    return "??", ""


def processar_rezdy(reservas, dias=None):
    hoje      = datetime.now()
    hoje_str  = hoje.strftime("%Y-%m-%d")
    if dias is None:
        recentes = reservas
    else:
        corte    = (hoje - timedelta(days=dias)).strftime("%Y-%m-%d")
        recentes = [b for b in reservas if _utc_to_brt_date(b.get("dateCreated") or "") >= corte]

    por_dia     = defaultdict(lambda: {"confirmadas": 0, "abandonadas": 0, "on_hold": 0, "cancelled": 0, "outras": 0, "receita": 0.0})
    por_produto = defaultdict(lambda: {"ordens": 0, "confirmadas": 0, "receita": 0.0})
    por_status  = defaultdict(int)
    por_fonte   = defaultdict(lambda: {"ordens": 0, "receita": 0.0})

    for b in recentes:
        data    = _utc_to_brt_date(b.get("dateCreated") or "")
        status  = b.get("status", "?")
        valor   = float(b.get("totalAmount", 0) or 0)
        fonte   = (b.get("source") or "ONLINE").upper()
        itens   = b.get("items", [])
        produto = itens[0].get("productName", "Desconhecido") if itens else "Desconhecido"

        por_status[status] += 1
        por_fonte[fonte]["ordens"]  += 1
        por_fonte[fonte]["receita"] += valor
        por_produto[produto]["ordens"]  += 1
        por_produto[produto]["receita"] += valor

        if status == "CONFIRMED":
            por_dia[data]["confirmadas"] += 1
            por_dia[data]["receita"]     += valor
            por_produto[produto]["confirmadas"] += 1
        elif status == "ABANDONED_CART":
            por_dia[data]["abandonadas"] += 1
        elif status == "ON_HOLD":
            por_dia[data]["on_hold"] += 1
            por_dia[data]["outras"] += 1
        elif status == "CANCELLED":
            por_dia[data]["cancelled"] += 1
            por_dia[data]["outras"] += 1
        else:
            por_dia[data]["outras"] += 1

    datas_com_dados = [d for d in por_dia.keys() if d]
    data_inicio = min(datas_com_dados) if datas_com_dados else (hoje - timedelta(days=89)).strftime("%Y-%m-%d")

    todos_dias = []
    cur = datetime.strptime(data_inicio, "%Y-%m-%d")
    while cur <= hoje:
        d_str = cur.strftime("%Y-%m-%d")
        v = por_dia[d_str]
        todos_dias.append({
            "data":        d_str,
            "confirmadas": v["confirmadas"],
            "abandonadas": v["abandonadas"],
            "on_hold":     v["on_hold"],
            "cancelled":   v["cancelled"],
            "outras":      v["outras"],
            "receita":     round(v["receita"], 2),
        })
        cur += timedelta(days=1)

    confirmadas_total = sum(b["confirmadas"] for b in todos_dias)
    abandonadas_total = sum(b["abandonadas"] for b in todos_dias)
    receita_total     = round(sum(b["receita"] for b in todos_dias), 2)
    ticket_medio      = round(receita_total / confirmadas_total, 2) if confirmadas_total else 0
    taxa_conv         = round(confirmadas_total / len(recentes) * 100, 1) if recentes else 0

    produtos_lista = sorted(
        [{"produto": k, **{kk: round(v[kk], 2) if kk == "receita" else v[kk] for kk in v}}
         for k, v in por_produto.items()],
        key=lambda x: x["receita"], reverse=True,
    )

    # Voos realizados: confirmados com tour_date < hoje (no período 90d)
    fulfilments = sum(
        1 for b in recentes
        if b.get("status") == "CONFIRMED"
        and b.get("items")
        and (b["items"][0].get("startTimeLocal") or "")[:10] < hoje_str
    )

    # Heatmap: mês da criação × mês do voo (todos os reservas buscados)
    heatmap = defaultdict(lambda: defaultdict(int))
    for b in reservas:
        if b.get("status") != "CONFIRMED":
            continue
        created_ym = _utc_to_brt_date(b.get("dateCreated") or "")[:7]
        itens = b.get("items", [])
        if not itens:
            continue
        tour_ym = (itens[0].get("startTimeLocal") or "")[:7]
        if created_ym and tour_ym:
            heatmap[created_ym][tour_ym] += 1
    heatmap_dict = {k: dict(v) for k, v in sorted(heatmap.items())}

    # Todos os bookings do período (compacto para JS) — apenas CONFIRMED
    todos_bookings = []
    for b in sorted(recentes, key=lambda x: x.get("dateCreated", ""), reverse=True):
        if b.get("status") != "CONFIRMED":
            continue
        itens   = b.get("items", [])
        produto = itens[0].get("productName", "-") if itens else "-"
        tour_dt = (itens[0].get("startTimeLocal") or "")[:10] if itens else ""
        pax     = sum(i.get("totalQuantity", 1) for i in itens) if itens else 1
        cc, cc_origem = pais_cliente(b)
        criado_por = b.get("createdBy") or {}
        vendedor   = f"{criado_por.get('firstName', '')} {criado_por.get('lastName', '')}".strip()
        todos_bookings.append({
            "n":  b.get("orderNumber", ""),
            "s":  b.get("status", ""),
            "p":  produto,
            "v":  round(float(b.get("totalAmount", 0) or 0), 2),
            "d":  _utc_to_brt_date(b.get("dateCreated") or ""),
            "t":  tour_dt,
            "f":  (b.get("source") or "ONLINE").upper(),
            "cc": cc,
            **({"ccf": cc_origem} if cc_origem else {}),
            "px": pax,
            "nome": (b.get("customer") or {}).get("name", "-"),
            "vend": vendedor,
            "com":  (b.get("comments") or "").strip(),
        })
        _pg = b.get("payments") or []
        for _k, _val in (
            ("ex",  sum(float(e.get("price") or 0) * (e.get("quantity") or 0) for i in itens for e in (i.get("extras") or []))),
            ("foc", sum(float(x.get("amount") or 0) for x in _pg if x.get("type") == "FREE")),
            ("cup", sum(float(x.get("amount") or 0) for x in _pg if x.get("type") == "PROMO_CODE")),
        ):
            if _val:
                todos_bookings[-1][_k] = round(_val, 2)
        _cpn = (b.get("coupon") or "").strip().upper() or next(
            ((x.get("label") or "").strip().upper() for x in _pg if x.get("type") == "PROMO_CODE" and (x.get("label") or "").strip()), "")
        if _cpn:
            todos_bookings[-1]["cpn"] = _cpn
        _exd = defaultdict(lambda: [0, 0.0])
        for i in itens:
            for e in (i.get("extras") or []):
                if e.get("quantity"):
                    _exd[e.get("name") or "?"][0] += e["quantity"]
                    _exd[e.get("name") or "?"][1] += float(e.get("price") or 0) * e["quantity"]
        if _exd:
            todos_bookings[-1]["exd"] = [[n, q, round(v, 2)] for n, (q, v) in _exd.items()]

    # Bookings CANCELLED/ON_HOLD de vendedores internos (não entram no todos_bookings
    # acima, que é só CONFIRMED e alimenta gráficos que assumem isso) — usado no card
    # e na tabela de reservas quando filtrando por vendedor
    bookings_vendedor_extra = []
    for b in sorted(recentes, key=lambda x: x.get("dateCreated", ""), reverse=True):
        if b.get("status") not in ("CANCELLED", "ON_HOLD"):
            continue
        criado_por = b.get("createdBy") or {}
        vendedor   = f"{criado_por.get('firstName', '')} {criado_por.get('lastName', '')}".strip()
        if not vendedor:
            continue
        itens   = b.get("items", [])
        produto = itens[0].get("productName", "-") if itens else "-"
        tour_dt = (itens[0].get("startTimeLocal") or "")[:10] if itens else ""
        pax     = sum(i.get("totalQuantity", 1) for i in itens) if itens else 1
        cc, cc_origem = pais_cliente(b)
        bookings_vendedor_extra.append({
            "n":  b.get("orderNumber", ""),
            "s":  b.get("status", ""),
            "p":  produto,
            "v":  round(float(b.get("totalAmount", 0) or 0), 2),
            "d":  _utc_to_brt_date(b.get("dateCreated") or ""),
            "t":  tour_dt,
            "f":  (b.get("source") or "ONLINE").upper(),
            "cc": cc,
            **({"ccf": cc_origem} if cc_origem else {}),
            "px": pax,
            "nome": (b.get("customer") or {}).get("name", "-"),
            "vend": vendedor,
            "com":  (b.get("comments") or "").strip(),
        })

    # ── Voos confirmados com cupom ─────────────────────────────────────────────
    voos_cupom   = []
    cupom_resumo = defaultdict(lambda: {"usos": 0, "receita": 0.0, "produtos": defaultdict(int)})
    for b in sorted(recentes, key=lambda x: x.get("dateCreated", ""), reverse=True):
        coupon = (b.get("coupon") or "").strip().upper()
        if not coupon or b.get("status") != "CONFIRMED":
            continue
        itens   = b.get("items", [])
        produto = itens[0].get("productName", "-") if itens else "-"
        tour_dt = (itens[0].get("startTimeLocal") or "")[:10] if itens else ""
        pax     = sum(
            sum(q.get("value", 0) for q in item.get("quantities", []))
            for item in itens
        ) or sum(i.get("totalQuantity", 1) for i in itens)
        valor = float(b.get("totalAmount", 0) or 0)
        voos_cupom.append({
            "numero":  b.get("orderNumber", ""),
            "coupon":  coupon,
            "produto": produto,
            "pax":     pax,
            "valor":   round(valor, 2),
            "data":    _utc_to_brt_date(b.get("dateCreated") or ""),
            "tour_dt": tour_dt,
            "nome":    (b.get("customer") or {}).get("name", "-"),
            "fonte":   (b.get("source") or "ONLINE").upper(),
        })
        cupom_resumo[coupon]["usos"]    += 1
        cupom_resumo[coupon]["receita"] += valor
        cupom_resumo[coupon]["produtos"][produto] += 1

    cupom_resumo_lista = sorted(
        [{"cupom": k, "usos": v["usos"], "receita": round(v["receita"], 2),
          "ticket": round(v["receita"] / v["usos"], 2) if v["usos"] else 0,
          "produto_top": max(v["produtos"], key=v["produtos"].get) if v["produtos"] else "-"}
         for k, v in cupom_resumo.items()],
        key=lambda x: x["usos"], reverse=True,
    )

    # ── Status por cupom: confirmados + abandonados + cancelados ──────────────
    cupom_status = defaultdict(lambda: {"CONFIRMED": 0, "ABANDONED_CART": 0, "CANCELLED": 0, "outros": 0})
    for b in recentes:
        coupon = (b.get("coupon") or "").strip().upper()
        if not coupon:
            continue
        status = b.get("status", "")
        if status == "CONFIRMED":
            cupom_status[coupon]["CONFIRMED"] += 1
        elif status == "ABANDONED_CART":
            cupom_status[coupon]["ABANDONED_CART"] += 1
        elif status == "CANCELLED":
            cupom_status[coupon]["CANCELLED"] += 1
        else:
            cupom_status[coupon]["outros"] += 1

    cupom_status_lista = sorted(
        [{"cupom": k,
          "conf":   v["CONFIRMED"],
          "aband":  v["ABANDONED_CART"],
          "canc":   v["CANCELLED"],
          "outros": v["outros"],
          "total":  v["CONFIRMED"] + v["ABANDONED_CART"] + v["CANCELLED"] + v["outros"]}
         for k, v in cupom_status.items()],
        key=lambda x: x["total"], reverse=True,
    )

    return {
        "total":          len(recentes),
        "confirmadas":    confirmadas_total,
        "abandonadas":    abandonadas_total,
        "outras":         len(recentes) - confirmadas_total - abandonadas_total,
        "receita":        receita_total,
        "ticket_medio":   ticket_medio,
        "taxa_conv":      taxa_conv,
        "fulfilments":    fulfilments,
        "por_dia":        todos_dias,
        "por_status":     dict(por_status),
        "por_produto":    produtos_lista,
        "por_fonte":      {k: {"ordens": v["ordens"], "receita": round(v["receita"], 2)}
                           for k, v in por_fonte.items()},
        "todos_bookings": todos_bookings,
        "bookings_vendedor_extra": bookings_vendedor_extra,
        "heatmap":        heatmap_dict,
        "voos_cupom":      voos_cupom,
        "cupom_resumo":    cupom_resumo_lista,
        "cupom_status":    cupom_status_lista,
    }


# ─── HTML ─────────────────────────────────────────────────────────────────────
def _versao_arquivo(caminho):
    """Hash curto do arquivo: muda a URL quando o JS muda e o navegador não usa cópia velha do cache."""
    import hashlib
    try:
        return hashlib.md5(pathlib.Path(caminho).read_bytes()).hexdigest()[:8]
    except OSError:
        return datetime.now().strftime("%Y%m%d%H%M")


def gerar_html(meta, rezdy_dados, camps_diario, criativos, atualizado_em, organico_fb=None, organico_ig=None, cupom_meta=None, ig_dados=None):
    d30 = meta["d30"]
    rz  = rezdy_dados

    # Remove campos pesados de rezdy_json (embutidos separado)
    _excluir = ("todos_bookings", "bookings_vendedor_extra", "heatmap", "voos_cupom", "cupom_resumo", "cupom_status")
    rz_slim = {k: v for k, v in rz.items() if k not in _excluir}
    meta_json         = json.dumps(meta,                   ensure_ascii=False)
    rezdy_json        = json.dumps(rz_slim,                ensure_ascii=False)
    camps_diario_json = json.dumps(camps_diario,           ensure_ascii=False)
    bookings_json     = json.dumps(rz["todos_bookings"],   ensure_ascii=False)
    bookings_vend_extra_json = json.dumps(rz["bookings_vendedor_extra"], ensure_ascii=False)
    heatmap_json      = json.dumps(rz["heatmap"],          ensure_ascii=False)
    criativos_json    = json.dumps(criativos if isinstance(criativos, dict) else {"d7": criativos, "d14": criativos, "d30": criativos, "d90": criativos}, ensure_ascii=False)
    organico_lista    = (organico_fb or []) + (organico_ig or [])
    organico_json     = json.dumps(organico_lista,         ensure_ascii=False)
    org_tem_dados     = bool(organico_lista)
    voos_cupom_json   = json.dumps(rz["voos_cupom"],       ensure_ascii=False)
    cupom_resumo_json = json.dumps(rz["cupom_resumo"],     ensure_ascii=False)
    cupom_status_json = json.dumps(rz["cupom_status"],     ensure_ascii=False)
    annotations_json  = json.dumps(carregar_annotations(), ensure_ascii=False)

    hoje_str   = datetime.now().strftime("%Y-%m-%d")
    d30_str    = (datetime.now() - timedelta(days=29)).strftime("%Y-%m-%d")
    d90_str    = rz["por_dia"][0]["data"] if rz["por_dia"] else (datetime.now() - timedelta(days=89)).strftime("%Y-%m-%d")

    def fmt_brl(v): return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    def fmt_n(v):   return f"{int(v):,}".replace(",", ".")
    def fmt_pct(v): return f"{v:.2f}%"

    # ── Card CUPONS: cruzamento Meta spend × Rezdy receita ────────────────────
    _cupom_meta = cupom_meta or {}
    _rezdy_receita = {c["cupom"]: c["receita"] for c in rz.get("cupom_resumo", [])}
    _rezdy_usos    = {c["cupom"]: c["usos"]    for c in rz.get("cupom_resumo", [])}
    _grupos_cupom = ["CARIOQUINHA", "VOABRASIL"]

    def _cupom_card_html(nome):
        investido = _cupom_meta.get(nome, 0.0)
        receita   = _rezdy_receita.get(nome, 0.0)
        usos      = _rezdy_usos.get(nome, 0)
        roi       = round(receita / investido, 2) if investido else 0
        roi_class = "color:var(--green)" if roi >= 1 else "color:var(--red)"
        roi_label = f"{roi:.2f}x" if investido else "—"
        inv_label = fmt_brl(investido) if investido else "—"
        return f"""
    <div class="card">
      <div style="font-weight:700;font-size:.85rem;margin-bottom:14px;letter-spacing:.06em">{nome}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px">
        <div>
          <div class="kpi-label">Investido Meta</div>
          <div style="font-size:1.05rem;font-weight:700;color:var(--indigo);font-variant-numeric:tabular-nums">{inv_label}</div>
        </div>
        <div>
          <div class="kpi-label">Receita Rezdy</div>
          <div style="font-size:1.05rem;font-weight:700;color:var(--green);font-variant-numeric:tabular-nums">{fmt_brl(receita) if receita else "—"}</div>
          <div style="font-size:.68rem;color:var(--sub);margin-top:2px">{usos} booking{"s" if usos != 1 else ""}</div>
        </div>
        <div>
          <div class="kpi-label">ROI</div>
          <div style="font-size:1.05rem;font-weight:700;{roi_class};font-variant-numeric:tabular-nums">{roi_label}</div>
          <div style="font-size:.68rem;color:var(--sub);margin-top:2px">receita/gasto</div>
        </div>
      </div>
    </div>"""

    _cupom_cards_html = "\n".join(_cupom_card_html(g) for g in _grupos_cupom)

    # ── Instagram ─────────────────────────────────────────────────────────────
    _ig = ig_dados or {}
    ig_json = json.dumps(_ig, ensure_ascii=False)


    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Vertical Rio — Marketing Dashboard</title>
<script src="https://cdn.tailwindcss.com"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/flatpickr/dist/themes/dark.css">
<script src="https://cdn.jsdelivr.net/npm/flatpickr"></script>
<script src="https://cdn.jsdelivr.net/npm/flatpickr/dist/l10n/pt.js"></script>
<style>
  :root {{
    --bg:#0f172a; --surface:#1e293b; --surface2:#263248;
    --border:#334155; --text:#f1f5f9; --sub:#94a3b8;
    --indigo:#6366f1; --green:#22c55e; --amber:#f59e0b;
    --red:#ef4444; --cyan:#06b6d4;
  }}
  body {{ background:var(--bg); color:var(--text); font-family:'Inter',system-ui,sans-serif; }}
  .vg-pag-tb {{ width:100%; border-collapse:collapse; font-size:.82rem; min-width:560px; }}
  .vg-pag-tb th {{ font-size:.68rem; color:var(--sub); font-weight:600; text-align:left; padding:6px 8px; border-bottom:1px solid var(--border); white-space:nowrap; }}
  .vg-pag-tb td {{ padding:8px; border-bottom:1px solid rgba(51,65,85,.5); font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .vg-pag-tb .r {{ text-align:right; }}
  .vg-pag-tb tr.tot td {{ font-weight:700; border-bottom:0; }}
  .vg-pag-tr {{ height:10px; background:rgba(148,163,184,.08); border-radius:4px; }}
  .vg-pag-br {{ height:10px; background:#6366f1; border-radius:0 4px 4px 0; min-width:2px; }}
  .vg-pag-tb tbody tr:hover td {{ background:rgba(99,102,241,.06); }}
  .vg-canais-roscas {{ display:grid; grid-template-columns:1fr 1fr; gap:24px; align-items:start; }}
  @media (max-width:640px) {{ .vg-canais-roscas {{ grid-template-columns:1fr; }} }}
  .vg-canal-met {{ background:none; border:0; color:var(--sub); font-size:.78rem; font-weight:600; padding:5px 12px; border-radius:7px; cursor:pointer; }}
  .vg-canal-met.on {{ background:var(--indigo); color:#fff; }}
  .vg-canais-tb {{ width:100%; border-collapse:collapse; font-size:.82rem; }}
  .vg-canais-tb th {{ font-size:.68rem; color:var(--sub); font-weight:600; text-align:left; padding:6px 8px; border-bottom:1px solid var(--border); white-space:nowrap; }}
  .vg-canais-tb td {{ padding:8px; border-bottom:1px solid rgba(51,65,85,.5); font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .vg-canais-tb .r {{ text-align:right; }}
  .vg-canais-tb tr.tot td {{ font-weight:700; border-bottom:0; }}
  .vg-canal-sw {{ display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:8px; vertical-align:-1px; }}
  .card {{ background:var(--surface); border:1px solid var(--border); border-radius:12px; padding:20px; }}
  .kpi-val {{ font-size:1.75rem; font-weight:700; line-height:1.1; }}
  .kpi-label {{ font-size:0.72rem; color:var(--sub); text-transform:uppercase; letter-spacing:.05em; margin-bottom:4px; }}
  .kpi-delta {{ font-size:0.75rem; margin-top:4px; color:var(--sub); }}
  .tab-btn {{ padding:8px 18px; border-radius:8px; font-size:.875rem; font-weight:500; cursor:pointer; border:none; transition:all .15s; }}
  .tab-btn.active {{ background:var(--indigo); color:#fff; }}
  .tab-btn:not(.active) {{ background:var(--surface2); color:var(--sub); }}
  .tab-btn:hover:not(.active) {{ background:var(--border); color:var(--text); }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:99px; font-size:.7rem; font-weight:600; }}
  .badge-green {{ background:rgba(34,197,94,.15); color:#22c55e; }}
  .badge-red   {{ background:rgba(239,68,68,.15);  color:#ef4444; }}
  .badge-amber {{ background:rgba(245,158,11,.15); color:#f59e0b; }}
  .badge-gray  {{ background:rgba(148,163,184,.1); color:#94a3b8; }}
  .badge-blue  {{ background:rgba(99,102,241,.15); color:#818cf8; }}
  table {{ width:100%; border-collapse:collapse; font-size:.82rem; }}
  th {{ color:var(--sub); font-weight:500; text-align:left; padding:8px 12px; border-bottom:1px solid var(--border); font-size:.72rem; text-transform:uppercase; letter-spacing:.04em; }}
  td {{ padding:9px 12px; border-bottom:1px solid rgba(51,65,85,.5); }}
  tr:last-child td {{ border-bottom:none; }}
  tr:hover td {{ background:rgba(99,102,241,.04); }}
  /* Flatpickr custom */
  .flatpickr-calendar {{ background:var(--surface) !important; border:1px solid var(--border) !important; border-radius:12px !important; box-shadow:0 20px 40px rgba(0,0,0,.5) !important; }}
  .flatpickr-day.selected, .flatpickr-day.startRange, .flatpickr-day.endRange {{ background:var(--indigo) !important; border-color:var(--indigo) !important; }}
  .flatpickr-day.inRange {{ background:rgba(99,102,241,.2) !important; border-color:transparent !important; }}
  .flatpickr-day:hover {{ background:var(--surface2) !important; }}
  .flatpickr-months {{ border-bottom:1px solid var(--border); }}
  .date-range-wrap {{ position:relative; display:flex; align-items:center; gap:8px; background:var(--surface2); border:1px solid var(--border); border-radius:10px; padding:8px 14px; cursor:pointer; transition:border-color .15s; min-width:280px; }}
  .date-range-wrap:hover {{ border-color:var(--indigo); }}
  .date-range-wrap input {{ background:transparent; border:none; outline:none; color:var(--text); font-size:.875rem; width:100%; cursor:pointer; }}
  .dn-sel {{ background:var(--surface2); color:var(--text); border:1px solid var(--border); border-radius:10px; padding:7px 10px; font-size:.8rem; cursor:pointer; outline:none; }}
  .dn-sel:hover, .dn-sel:focus {{ border-color:var(--indigo); }}
  .dn-btn {{ padding:6px 11px !important; font-size:.8rem !important; }}
  ::-webkit-scrollbar {{ width:6px; height:6px; }}
  ::-webkit-scrollbar-track {{ background:var(--bg); }}
  ::-webkit-scrollbar-thumb {{ background:var(--border); border-radius:3px; }}
  /* Delta indicators */
  .delta-up {{ color:var(--green) !important; }}
  .delta-dn {{ color:var(--red)   !important; }}
  .kpi-delta[data-delta] {{ font-size:.72rem; margin-top:4px; }}
  /* Heatmap tooltip */
  #heatmap-container td[title] {{ cursor:default; }}
  /* Anomalia badge */
  .badge-anomalia {{ background:rgba(239,68,68,.18); color:#fca5a5; animation:pulse 2s infinite; }}
  @keyframes pulse {{ 0%,100%{{opacity:1}} 50%{{opacity:.6}} }}
  /* Mobile */
  @media(max-width:640px){{
    main {{ padding-left:10px!important; padding-right:10px!important; }}
    header .max-w-screen-xl {{ padding-left:12px; padding-right:12px; }}
    .kpi-val {{ font-size:1.25rem!important; }}
    .tab-btn {{ padding:6px 11px; font-size:.78rem; }}
    .date-range-wrap {{ min-width:160px; }}
    th,td {{ padding:6px 8px; font-size:.74rem; }}
    .card {{ padding:14px; }}
    canvas {{ max-height:220px; }}
  }}
  @media(max-width:480px){{
    .flex.flex-wrap.items-center.justify-between {{ flex-direction:column; align-items:flex-start; }}
  }}
</style>
</head>
<body>
<div id="faixa-teste" style="position:sticky;top:0;z-index:9999;background:#f59e0b;color:#111;font:600 13px/1.4 system-ui,sans-serif;text-align:center;padding:8px 12px">🧪 AMBIENTE DE TESTES — cópia isolada do dashboard. Os dados aqui não se atualizam sozinhos. Versão oficial: <a href="https://performance-sketch.github.io/REPORTCLAUDE/" style="color:#111">performance-sketch.github.io/REPORTCLAUDE</a></div>

<!-- HEADER -->
<header class="border-b" style="border-color:var(--border);background:var(--surface)">
  <div class="max-w-screen-xl mx-auto px-6 py-4 flex items-center justify-between flex-wrap gap-3">
    <div class="flex items-center gap-3">
      <div style="width:36px;height:36px;background:var(--indigo);border-radius:8px;display:flex;align-items:center;justify-content:center;">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
      </div>
      <div>
        <div style="font-weight:700;font-size:1rem;line-height:1.1">Vertical Rio</div>
        <div style="font-size:.7rem;color:var(--sub)">Marketing Dashboard</div>
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
      <div style="font-size:.75rem;color:var(--sub)">
        <span style="color:var(--green)">●</span> Gerado em <strong style="color:var(--text)">{atualizado_em}</strong>
      </div>
      <div style="position:relative">
        <button id="refresh-btn" onclick="toggleRefreshMenu(event)" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:6px 12px;font-size:.75rem;cursor:pointer;display:flex;align-items:center;gap:6px">
          <span>🔄</span> Atualizar dados
        </button>
        <div id="refresh-menu" style="display:none;position:absolute;right:0;top:calc(100% + 6px);background:var(--surface);border:1px solid var(--border);border-radius:8px;box-shadow:0 12px 28px rgba(0,0,0,.35);min-width:270px;z-index:50;overflow:hidden">
          <div style="padding:10px 14px;font-size:.72rem;color:var(--text);border-bottom:1px solid var(--border)">✅ Atualização automática a cada 15 min</div>
          <a href="https://github.com/performance-sketch/REPORTCLAUDE/actions/workflows/update-meta.yml" target="_blank" rel="noopener" style="display:block;padding:10px 14px;font-size:.78rem;color:var(--text);text-decoration:none;border-bottom:1px solid var(--border)">📊 Forçar atualização agora — Meta Ads</a>
          <a href="https://github.com/performance-sketch/REPORTCLAUDE/actions/workflows/update-rezdy.yml" target="_blank" rel="noopener" style="display:block;padding:10px 14px;font-size:.78rem;color:var(--text);text-decoration:none">🎟️ Forçar atualização agora — Rezdy (dashboard completo)</a>
          <div style="padding:8px 14px;font-size:.66rem;color:var(--sub);border-top:1px solid var(--border)">Os dados já se atualizam sozinhos. Use os links acima só se quiser forçar uma atualização imediata (abre o GitHub Actions — clique em "Run workflow" lá).</div>
        </div>
      </div>
    </div>
  </div>
</header>

<!-- NAV + DATE PICKER -->
<div class="max-w-screen-xl mx-auto px-6 pt-5 pb-3">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <div class="flex gap-2 flex-wrap">
      <button class="tab-btn active" onclick="switchTab('visao',this)">Visão Geral</button>
      <button class="tab-btn" onclick="switchTab('meta',this)">Meta Ads</button>
      <button class="tab-btn" onclick="switchTab('rezdy',this)">Rezdy Bookings</button>
      <button class="tab-btn" data-tab-btn="comparativo" onclick="switchTab('comparativo',this)">Comparativo Mensal</button>
    </div>
    <!-- Date range picker global -->
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
      <div class="date-range-wrap">
        <input type="text" id="date-range" placeholder="Selecione o período" readonly>
      </div>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
        <button class="tab-btn dn-btn" onclick="shiftRange(-1)" title="Período anterior">◀</button>
        <button class="tab-btn dn-btn" onclick="shiftRange(1)" title="Próximo período">▶</button>
        <select id="range-preset" class="dn-sel" onchange="applyPreset(this.value)" title="Atalhos de período">
          <option value="">Atalhos…</option>
          <optgroup label="Passado">
            <option value="7d">Últimos 7 dias</option>
            <option value="30d">Últimos 30 dias</option>
            <option value="90d">Últimos 90 dias</option>
            <option value="mes-ant">Mês anterior</option>
            <option value="ciclo-ant">Ciclo anterior (26→25)</option>
          </optgroup>
          <optgroup label="Atual">
            <option value="mes-atual">Mês atual</option>
            <option value="ciclo-atual">Ciclo atual (26→25)</option>
            <option value="ano-atual">Ano atual</option>
          </optgroup>
          <optgroup label="Futuro (voos agendados)">
            <option value="prox-30">Próximos 30 dias</option>
            <option value="prox-90">Próximos 90 dias</option>
            <option value="mes-prox">Próximo mês</option>
            <option value="ciclo-prox">Próximo ciclo (26→25)</option>
            <option value="futuro">Todos os voos futuros</option>
          </optgroup>
          <option value="tudo">Todo o período com dados</option>
        </select>
        <select id="range-mes" class="dn-sel" onchange="applyMes(this.value)" title="Ir para um mês"></select>
      </div>
      <div id="range-label" style="font-size:.78rem;color:var(--sub);white-space:nowrap"></div>
    </div>
  </div>
</div>

<main class="max-w-screen-xl mx-auto px-6 pb-12">

<!-- ═══════════════════════════ VISÃO GERAL ═══════════════════════════════ -->
<div id="tab-visao" class="tab-content pt-3">

  <div class="mb-2 mt-1" style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.08em">Meta Ads</div>
  <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5" id="vg-meta-kpis">
    <div class="card"><div class="kpi-label">Gasto</div><div class="kpi-val" id="vg-gasto" style="color:var(--indigo)">{fmt_brl(d30["gasto"])}</div><div class="kpi-delta" id="vg-gasto-delta"></div></div>
    <div class="card"><div class="kpi-label">Impressões</div><div class="kpi-val" id="vg-impr">{fmt_n(d30["impressoes"])}</div><div class="kpi-delta" id="vg-impr-delta"></div></div>
    <div class="card"><div class="kpi-label">CTR</div><div class="kpi-val" id="vg-ctr" style="color:var(--cyan)">{fmt_pct(d30["ctr"])}</div><div class="kpi-delta" id="vg-ctr-delta"></div></div>
    <div class="card"><div class="kpi-label">CPC Médio</div><div class="kpi-val" id="vg-cpc">{fmt_brl(d30["cpc"])}</div><div class="kpi-delta" id="vg-cpc-delta"></div></div>
  </div>

  <div class="mb-2" style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.08em">Rezdy</div>
  <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
    <div class="card"><div class="kpi-label">Receita Confirmada</div><div class="kpi-val" id="vg-receita" style="color:var(--green)">{fmt_brl(rz["receita"])}</div><div class="kpi-delta" id="vg-receita-delta"></div></div>
    <div class="card"><div class="kpi-label">Confirmadas</div><div class="kpi-val" id="vg-conf">{rz["confirmadas"]}</div><div class="kpi-delta" id="vg-conf-sub">{rz["total"]} total ({fmt_pct(rz["taxa_conv"])} conv.)</div></div>
    <div class="card"><div class="kpi-label">Ticket Médio</div><div class="kpi-val" id="vg-ticket">{fmt_brl(rz["ticket_medio"])}</div><div class="kpi-delta" id="vg-ticket-delta"></div></div>
    <div class="card"><div class="kpi-label">CPA (Gasto÷Conf.)</div><div class="kpi-val" id="vg-cpa" style="color:var(--amber)">—</div><div class="kpi-delta" id="vg-cpa-delta"></div></div>
    <div class="card"><div class="kpi-label">Ticket Médio Online</div><div class="kpi-val" id="vg-tk-online">—</div><div class="kpi-delta" id="vg-tk-online-delta"></div><div style="font-size:.68rem;color:var(--sub);margin-top:2px" id="vg-tk-online-sub"></div></div>
    <div class="card"><div class="kpi-label">Ticket Médio Interno</div><div class="kpi-val" id="vg-tk-interno">—</div><div class="kpi-delta" id="vg-tk-interno-delta"></div><div style="font-size:.68rem;color:var(--sub);margin-top:2px" id="vg-tk-interno-sub"></div></div>
  </div>

  <!-- VALORES RECEBIDOS POR MEIO DE PAGAMENTO -->
  <div class="mb-2" style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.08em">Valores recebidos por meio de pagamento</div>
  <div class="card mb-6" id="vg-pag">
    <div style="font-weight:600;font-size:.9rem;margin-bottom:14px">Recebido por gateway <span style="font-weight:400;color:var(--sub);font-size:.75rem">· pagamentos das reservas confirmadas no período selecionado (pela data da reserva) · Stripe, PayPal, Rede, GetYourGuide e outros</span></div>
    <div style="overflow-x:auto">
      <table class="vg-pag-tb">
        <thead><tr><th>Gateway</th><th style="width:40%"></th><th class="r">Valor recebido</th><th class="r">% do recebido</th><th class="r">Pedidos</th></tr></thead>
        <tbody id="vg-pag-body"><tr><td colspan="5" style="color:var(--sub)">Carregando pagamentos…</td></tr></tbody>
      </table>
    </div>
    <div id="vg-pag-nao" style="font-size:.74rem;color:var(--sub);margin-top:12px;line-height:1.6"></div>
  </div>

  <!-- CUPONS -->
  <div class="mb-2" style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.08em">Cupons</div>
  <div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-5">
{_cupom_cards_html}
  </div>

  <!-- Charts row 1 -->
  <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-4">
    <div class="card"><div class="flex items-center justify-between mb-4 flex-wrap gap-2"><div style="font-weight:600;font-size:.9rem" class="meta-view-title">Gasto & Cliques Diários</div><div class="flex gap-1"><button onclick="setMetaView('dia')" class="tab-btn active meta-view-btn meta-view-btn-dia" style="padding:3px 10px;font-size:.72rem">Dia</button><button onclick="setMetaView('semana')" class="tab-btn meta-view-btn meta-view-btn-semana" style="padding:3px 10px;font-size:.72rem">Semana</button><button onclick="setMetaView('mes')" class="tab-btn meta-view-btn meta-view-btn-mes" style="padding:3px 10px;font-size:.72rem">Mês</button></div></div><canvas id="chartMetaDiario" height="200"></canvas></div>
    <div class="card"><div class="flex items-center justify-between mb-4 flex-wrap gap-2"><div style="font-weight:600;font-size:.9rem" class="rezdy-view-title">Bookings Dia &amp; Fulfilments Dia</div><div class="flex gap-1"><button onclick="setRezdyView('dia')" class="tab-btn active rezdy-view-btn rezdy-view-btn-dia" style="padding:3px 10px;font-size:.72rem">Dia</button><button onclick="setRezdyView('semana')" class="tab-btn rezdy-view-btn rezdy-view-btn-semana" style="padding:3px 10px;font-size:.72rem">Semana</button><button onclick="setRezdyView('mes')" class="tab-btn rezdy-view-btn rezdy-view-btn-mes" style="padding:3px 10px;font-size:.72rem">Mês</button></div></div><canvas id="chartRezdyDiario" height="200"></canvas></div>
  </div>

  <!-- Investimento Meta x Bookings -->
  <div class="card mb-4">
    <div class="flex items-center justify-between mb-2 flex-wrap gap-2"><div style="font-weight:600;font-size:.9rem" id="inv-title">Investimento Meta × Bookings (semanal)</div><div class="flex gap-1"><button onclick="setInvView('dia')" class="tab-btn inv-view-btn inv-view-btn-dia" style="padding:3px 10px;font-size:.72rem">Dia</button><button onclick="setInvView('semana')" class="tab-btn active inv-view-btn inv-view-btn-semana" style="padding:3px 10px;font-size:.72rem">Semana</button><button onclick="setInvView('mes')" class="tab-btn inv-view-btn inv-view-btn-mes" style="padding:3px 10px;font-size:.72rem">Mês</button></div></div>
    <div style="font-size:.75rem;color:var(--sub);margin-bottom:14px">Gasto no Meta Ads comparado com os bookings confirmados por data da reserva. "Online" = reservas feitas pelo site/checkout, as mais sensíveis ao anúncio.</div>
    <canvas id="chartInvBookings" height="110"></canvas>
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mt-4" id="inv-stats"></div>
    <div id="inv-leitura" style="font-size:.8rem;color:var(--sub);margin-top:12px;line-height:1.5"></div>
  </div>

  <!-- Funnel -->
  <div class="card mb-4">
    <div style="font-weight:600;font-size:.9rem;margin-bottom:20px">Funil: Meta Ads → Rezdy</div>
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3" id="funnel-grid">
      <div style="text-align:center">
        <div class="kpi-val" id="fn-impr" style="color:var(--indigo)">{fmt_n(d30["impressoes"])}</div>
        <div style="font-size:.75rem;color:var(--sub);margin-top:2px">Impressões</div>
        <div style="width:100%;height:4px;background:var(--indigo);border-radius:2px;margin-top:8px;opacity:.6"></div>
      </div>
      <div style="text-align:center">
        <div class="kpi-val" id="fn-click" style="color:var(--cyan)">{fmt_n(d30["cliques"])}</div>
        <div style="font-size:.75rem;color:var(--sub);margin-top:2px">Cliques</div>
        <div id="fn-ctr-lbl" style="font-size:.7rem;color:var(--cyan);margin-top:2px">{fmt_pct(d30["ctr"])} CTR</div>
        <div style="width:100%;height:4px;background:var(--cyan);border-radius:2px;margin-top:6px;opacity:.6"></div>
      </div>
      <div style="text-align:center">
        <div class="kpi-val" id="fn-total" style="color:var(--amber)">{rz["total"]}</div>
        <div style="font-size:.75rem;color:var(--sub);margin-top:2px">Reservas Geradas</div>
        <div style="width:100%;height:4px;background:var(--amber);border-radius:2px;margin-top:6px;opacity:.6"></div>
      </div>
      <div style="text-align:center">
        <div class="kpi-val" id="fn-conf" style="color:var(--green)">{rz["confirmadas"]}</div>
        <div style="font-size:.75rem;color:var(--sub);margin-top:2px">Confirmadas</div>
        <div id="fn-taxa-lbl" style="font-size:.7rem;color:var(--green);margin-top:2px">{fmt_pct(rz["taxa_conv"])} taxa</div>
        <div style="width:100%;height:4px;background:var(--green);border-radius:2px;margin-top:6px;opacity:.6"></div>
      </div>
    </div>
  </div>

  <!-- Charts row 2 -->
  <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
    <div class="card"><div style="font-weight:600;font-size:.9rem;margin-bottom:16px">Receita por Produto (período)</div><canvas id="chartProdutos" height="220"></canvas></div>
    <div class="card"><div style="font-weight:600;font-size:.9rem;margin-bottom:16px">Gasto por Campanha (30d)</div><canvas id="chartCampanhas" height="220"></canvas></div>
  </div>

</div><!-- /tab-visao -->


<!-- ═══════════════════════════ META ADS ══════════════════════════════════ -->
<div id="tab-meta" class="tab-content pt-3" style="display:none">

  <div class="grid grid-cols-2 gap-3 mb-5" id="meta-kpis-cards">
    <div class="card"><div class="kpi-label">Gasto</div><div class="kpi-val" id="mk-gasto" style="color:var(--indigo)">{fmt_brl(d30["gasto"])}</div><div class="kpi-delta" id="mk-gasto-delta"></div></div>
    <div class="card"><div class="kpi-label">Impressões</div><div class="kpi-val" id="mk-impr">{fmt_n(d30["impressoes"])}</div><div class="kpi-delta" id="mk-impr-delta"></div></div>
    <div class="card"><div class="kpi-label">Cliques</div><div class="kpi-val" id="mk-click">{fmt_n(d30["cliques"])}</div><div class="kpi-delta" id="mk-click-delta"></div></div>
    <div class="card"><div class="kpi-label">CTR</div><div class="kpi-val" id="mk-ctr" style="color:var(--cyan)">{fmt_pct(d30["ctr"])}</div><div class="kpi-delta" id="mk-ctr-delta"></div></div>
    <div class="card"><div class="kpi-label">CPC</div><div class="kpi-val" id="mk-cpc">{fmt_brl(d30["cpc"])}</div><div class="kpi-delta" id="mk-cpc-delta"></div></div>
    <div class="card"><div class="kpi-label">CPM</div><div class="kpi-val" id="mk-cpm">{fmt_brl(d30["cpm"])}</div><div class="kpi-delta" id="mk-cpm-delta"></div></div>
    <div class="card"><div class="kpi-label">Conv. Iniciadas</div><div class="kpi-val" id="mk-conv" style="color:var(--green)">{fmt_n(d30["conversas"])}</div><div class="kpi-delta" id="mk-conv-delta"></div></div>
    <div class="card"><div class="kpi-label">Conexões Msg</div><div class="kpi-val" id="mk-conx" style="color:var(--sub)">{fmt_n(d30["conexoes"])}</div><div class="kpi-delta" id="mk-conx-delta"></div></div>
  </div>

  <!-- Gráfico diário + Campanhas lado a lado -->
  <div class="grid grid-cols-2 gap-4 mb-5">
    <div class="card">
      <div class="flex items-center justify-between mb-4 flex-wrap gap-2"><div style="font-weight:600;font-size:.9rem" class="meta-view-title">Gasto & Cliques Diários</div><div class="flex gap-1"><button onclick="setMetaView('dia')" class="tab-btn active meta-view-btn meta-view-btn-dia" style="padding:3px 10px;font-size:.72rem">Dia</button><button onclick="setMetaView('semana')" class="tab-btn meta-view-btn meta-view-btn-semana" style="padding:3px 10px;font-size:.72rem">Semana</button><button onclick="setMetaView('mes')" class="tab-btn meta-view-btn meta-view-btn-mes" style="padding:3px 10px;font-size:.72rem">Mês</button></div></div>
      <canvas id="chartMetaDiario2" height="260"></canvas>
    </div>
    <div class="card">
      <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
        <div style="font-weight:600;font-size:.9rem" id="camps-title">Campanhas</div>
      </div>
      <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Campanha</th>
            <th style="text-align:right">Gasto</th>
            <th style="text-align:right">Impressões</th>
            <th style="text-align:right">Cliques</th>
            <th style="text-align:right">CTR</th>
            <th style="text-align:right">CPC</th>
            <th style="text-align:right" title="conversation_started_7d">Msg. Iniciadas</th>
            <th style="text-align:right" title="Gasto ÷ mensagens iniciadas">Custo/Msg</th>
            <th style="text-align:right" title="omni_add_to_cart">Adic. Carrinho</th>
            <th style="text-align:right" title="Gasto ÷ adições ao carrinho">Custo/Carrinho</th>
          </tr>
        </thead>
        <tbody id="camps-body"></tbody>
      </table>
      </div>
    </div>
  </div><!-- /grid gráfico+campanhas -->

  <!-- Criativos -->
  <div class="card mt-5">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem" id="criativos-title">🎨 Criativos</div>
      <span class="badge badge-gray">agrupado por tipo · clique no grupo para minimizar</span>
    </div>
    <div id="criativos-content" style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th style="width:140px">ID Criativo</th>
            <th>Nome do Anúncio</th>
            <th style="text-align:right">Impressões</th>
            <th style="text-align:right">CTR</th>
            <th style="text-align:right">CPC</th>
            <th style="text-align:right" title="Custo por mensagem (MSG) ou por adição ao carrinho (CONV/TRAF)">Custo/Resultado</th>
            <th style="text-align:right">Resultados</th>
          </tr>
        </thead>
        <tbody id="criativos-body"></tbody>
      </table>
    </div>
  </div>

  <!-- Investimento por link de destino -->
  <div class="card mt-5">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem" id="links-title">🔗 Investimento por link de destino</div>
      <span class="badge badge-gray">soma dos anúncios que levam a cada link · UTMs ignoradas</span>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Destino</th>
            <th>Link</th>
            <th style="text-align:right">Anúncios</th>
            <th style="text-align:right">Investido</th>
            <th style="text-align:right">% do total</th>
            <th style="text-align:right">Impressões</th>
            <th style="text-align:right">Cliques</th>
            <th style="text-align:right">CTR</th>
            <th style="text-align:right">CPC</th>
          </tr>
        </thead>
        <tbody id="links-body"></tbody>
      </table>
    </div>
  </div>

</div><!-- /tab-meta -->




<!-- ═══════════════════════════ REZDY ════════════════════════════════════ -->
<div id="tab-rezdy" class="tab-content pt-3" style="display:none">

  <div class="card mb-5" id="rk-kpis">
  <div style="font-weight:600;font-size:.9rem;margin-bottom:12px">Indicadores do período</div>
  <div class="grid grid-cols-2 gap-3">
    <div class="card"><div class="kpi-label">Total Reservas</div><div class="kpi-val" id="rk-total">{rz["total"]}</div><div class="kpi-delta" id="rk-total-delta"></div></div>
    <div class="card"><div class="kpi-label">Confirmadas</div><div class="kpi-val" id="rk-conf" style="color:var(--green)">{rz["confirmadas"]}</div><div class="kpi-delta" id="rk-conf-delta"></div></div>
    <div class="card"><div class="kpi-label">Fulfilments</div><div class="kpi-val" id="rk-fulfilments" style="color:var(--cyan)">{rz["fulfilments"]}</div><div class="kpi-delta" id="rk-fulfilments-sub">pelo dia do voo</div></div>
    <div class="card"><div class="kpi-label">Abandonadas</div><div class="kpi-val" id="rk-aband" style="color:var(--red)">{rz["abandonadas"]}</div><div class="kpi-delta" id="rk-aband-delta"></div></div>
    <div class="card"><div class="kpi-label">Receita</div><div class="kpi-val" id="rk-receita" style="color:var(--green);font-size:1.2rem">{fmt_brl(rz["receita"])}</div><div class="kpi-delta" id="rk-receita-delta"></div></div>
    <div class="card"><div class="kpi-label">Ticket Médio</div><div class="kpi-val" id="rk-ticket" style="font-size:1.3rem">{fmt_brl(rz["ticket_medio"])}</div><div class="kpi-delta" id="rk-ticket-delta"></div></div>
    <div class="card"><div class="kpi-label">Taxa Conversão</div><div class="kpi-val" id="rk-taxa" style="color:var(--cyan)">{fmt_pct(rz["taxa_conv"])}</div><div class="kpi-delta" id="rk-taxa-delta"></div></div>
    <div class="card"><div class="kpi-label">Projeção Mensal</div><div class="kpi-val" id="rk-proj" style="color:var(--amber);font-size:1.2rem">—</div><div class="kpi-delta" id="rk-proj-sub">confirmações estimadas</div></div>
  </div>
  </div>

  <!-- VENDAS POR CANAL -->
  <div class="mb-2" style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.08em">Vendas por canal</div>
  <div class="card mb-6" id="vg-canais">
    <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px">
      <div style="font-weight:600;font-size:.9rem">Online × Interno × GYG (Negotiated Rate) <span style="font-weight:400;color:var(--sub);font-size:.75rem">· reservas confirmadas pela data da reserva · período atual × período de comparação</span></div>
      <div style="display:inline-flex;background:var(--surface2);border:1px solid var(--border);border-radius:9px;padding:3px;gap:3px">
        <button type="button" class="vg-canal-met" data-met="receita" onclick="setCanalMetrica('receita')">Receita</button>
        <button type="button" class="vg-canal-met" data-met="reservas" onclick="setCanalMetrica('reservas')">Reservas</button>
      </div>
    </div>
    <div class="vg-canais-roscas">
      <div style="text-align:center">
        <div style="font-size:.72rem;font-weight:600;color:var(--sub);text-transform:uppercase;letter-spacing:.06em">Período atual</div>
        <div id="vg-canais-per" style="font-size:.72rem;color:var(--sub);margin:2px 0 8px">—</div>
        <div style="position:relative;width:200px;height:200px;margin:0 auto">
          <canvas id="chartCanais" style="position:relative;z-index:1" role="img" aria-label="Gráfico de rosca: vendas por canal (período atual)"></canvas>
          <div style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;pointer-events:none;text-align:center;z-index:0">
            <div id="vg-canais-total" style="font-size:1rem;font-weight:700;font-variant-numeric:tabular-nums">—</div>
            <div id="vg-canais-total-lbl" style="font-size:.68rem;color:var(--sub);margin-top:2px">receita total</div>
          </div>
        </div>
      </div>
      <div style="text-align:center">
        <div style="font-size:.72rem;font-weight:600;color:var(--sub);text-transform:uppercase;letter-spacing:.06em">Comparativo</div>
        <div id="vg-canais-perAnt" style="font-size:.72rem;color:var(--sub);margin:2px 0 8px">—</div>
        <div style="position:relative;width:200px;height:200px;margin:0 auto">
          <canvas id="chartCanaisAnt" style="position:relative;z-index:1" role="img" aria-label="Gráfico de rosca: vendas por canal (comparativo)"></canvas>
          <div style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;pointer-events:none;text-align:center;z-index:0">
            <div id="vg-canais-totalAnt" style="font-size:1rem;font-weight:700;font-variant-numeric:tabular-nums">—</div>
            <div id="vg-canais-total-lblAnt" style="font-size:.68rem;color:var(--sub);margin-top:2px">receita total</div>
          </div>
        </div>
      </div>
    </div>
    <div style="overflow-x:auto;margin-top:18px">
      <table class="vg-canais-tb">
        <thead><tr><th>Canal</th><th class="r">Atual</th><th class="r">% atual</th><th class="r">Comparativo</th><th class="r">% comp.</th><th class="r">Variação</th><th class="r">Ticket médio atual</th><th class="r">Ticket médio comp.</th></tr></thead>
        <tbody id="vg-canais-body"></tbody>
      </table>
    </div>
  </div>

  <!-- Bookings & Fulfilments × Meteorologia (Open-Meteo, Lagoa) -->
  <div class="card mb-5" id="clima-card">
    <div class="flex items-center justify-between mb-3 flex-wrap gap-2">
      <div>
        <div style="font-weight:600;font-size:.9rem">🌧️ Bookings &amp; Fulfilments × Chuva</div>
        <div id="clima-sub" style="font-size:.75rem;color:var(--sub);margin-top:2px">Chuva diária na Lagoa (Open-Meteo) · status pelo pico de chuva por hora</div>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <div style="display:flex;gap:4px">
          <button onclick="setClimaAgreg('dia')"    id="clima-ag-dia"    class="tab-btn active" style="padding:3px 10px;font-size:.72rem">Dia</button>
          <button onclick="setClimaAgreg('semana')" id="clima-ag-semana" class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Semana</button>
          <button onclick="setClimaAgreg('mes')"    id="clima-ag-mes"    class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Mês</button>
        </div>
        <div style="display:flex;gap:4px">
          <button onclick="setClimaMetrica('bk')"  id="clima-btn-bk"  class="tab-btn active" style="padding:3px 10px;font-size:.72rem">Bookings</button>
          <button onclick="setClimaMetrica('pax')" id="clima-btn-pax" class="tab-btn"        style="padding:3px 10px;font-size:.72rem">PAX</button>
        </div>
        <button id="clima-toggle" onclick="toggleCard('clima-body','clima-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
      </div>
    </div>
    <div id="clima-body">
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:8px;font-size:.72rem;color:#94a3b8">
        <span>Filtrar dias:</span>
        <button onclick="climaFiltroRapido('todos')"  class="tab-btn" style="padding:2px 9px;font-size:.7rem">Todos</button>
        <button onclick="climaFiltroRapido('chuva')"  class="tab-btn" style="padding:2px 9px;font-size:.7rem">Só dias com chuva</button>
        <button onclick="climaFiltroRapido('forte')"  class="tab-btn" style="padding:2px 9px;font-size:.7rem">Só chuva forte</button>
        <button onclick="climaFiltroRapido('seco')"   class="tab-btn" style="padding:2px 9px;font-size:.7rem">Só dias secos</button>
        <span style="margin-left:6px">· clique na legenda para ligar/desligar · clique num dia para ver o detalhe</span>
      </div>
      <div id="clima-legenda" style="display:flex;gap:8px;flex-wrap:wrap;font-size:.72rem;color:#94a3b8;margin-bottom:10px"></div>
      <div style="position:relative"><canvas id="chartClima" height="110" style="cursor:pointer"></canvas></div>
      <div id="clima-dia" style="display:none;margin-top:10px"></div>
      <div class="flex items-center justify-between flex-wrap gap-2" style="margin:22px 0 10px">
        <div style="font-weight:600;font-size:.9rem">📉 Impacto da chuva em bookings e voos</div>
        <div style="display:flex;gap:4px">
          <button onclick="setClimaBase('periodo')"   id="clima-base-periodo"   class="tab-btn active" style="padding:3px 10px;font-size:.72rem">Período selecionado</button>
          <button onclick="setClimaBase('historico')" id="clima-base-historico" class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Histórico desde jan/25</button>
        </div>
      </div>
      <div id="clima-insights" class="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4"></div>
      <div style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>Status</th>
            <th style="text-align:right">Dias</th>
            <th style="text-align:right">Chuva média</th>
            <th style="text-align:right">Nuvens</th>
            <th style="text-align:right" id="clima-th-bk">Bookings / dia</th>
            <th style="text-align:right">vs sem chuva</th>
            <th style="text-align:right">vs mesmo dia da semana</th>
            <th style="text-align:right" id="clima-th-ff">Fulfilments / dia</th>
            <th style="text-align:right">vs sem chuva</th>
            <th style="text-align:right">vs mesmo dia da semana</th>
            <th style="text-align:right">Dias sem voo</th>
          </tr></thead>
          <tbody id="clima-tbody"></tbody>
        </table>
      </div>
      <div id="clima-status" style="font-size:.72rem;color:var(--sub);margin-top:8px"></div>
      <div style="font-size:.7rem;color:var(--sub);margin-top:10px">Status do dia pelo maior volume de chuva em 1 hora: Seco = 0 mm · Traço &lt; 0,5 mm/h · Fraca &lt; 1 mm/h · Moderada &lt; 2 mm/h · Forte ≥ 2 mm/h. Bookings pela data da reserva; fulfilments pela data do voo (reservas confirmadas). Clima: Open-Meteo, Lagoa (−22,97, −43,21).</div>
    </div>
  </div>

  <!-- Carrinhos Abandonados / On Hold / Outros status por dia -->
  <div class="card mb-5">
    <div class="flex items-center justify-between mb-3 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem">Bookings por Status &amp; Dia (Confirmados, Abandonados, On Hold, Outros)</div>
      <div style="display:flex;gap:4px">
        <button onclick="setRezdyView('dia')"    class="tab-btn active rezdy-view-btn rezdy-view-btn-dia"    style="padding:3px 10px;font-size:.72rem">Dia</button>
        <button onclick="setRezdyView('semana')" class="tab-btn rezdy-view-btn rezdy-view-btn-semana" style="padding:3px 10px;font-size:.72rem">Semana</button>
        <button onclick="setRezdyView('mes')"    class="tab-btn rezdy-view-btn rezdy-view-btn-mes"    style="padding:3px 10px;font-size:.72rem">Mês</button>
      </div>
    </div>
    <canvas id="chartRezdyStatusDiario" height="200"></canvas>
  </div>

  <!-- Bookings por Fonte + Booking vs Fulfilment lado a lado -->
  <div class="grid grid-cols-2 gap-4 mb-5">
    <div class="card">
      <div class="flex items-center justify-between mb-3 flex-wrap gap-2">
        <div style="font-weight:600;font-size:.9rem">Bookings: Online vs Interno vs Outros</div>
        <div style="display:flex;gap:6px">
          <button onclick="setFonteView('dia')"   id="fonte-btn-dia"    class="tab-btn active" style="padding:4px 12px;font-size:.75rem">Dia</button>
          <button onclick="setFonteView('semana')" id="fonte-btn-semana" class="tab-btn"         style="padding:4px 12px;font-size:.75rem">Semana</button>
          <button onclick="setFonteView('mes')"    id="fonte-btn-mes"    class="tab-btn"         style="padding:4px 12px;font-size:.75rem">Mês</button>
        </div>
      </div>
      <canvas id="chartBookingsFonte" height="200"></canvas>
    </div>
    <div class="card">
      <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
        <div style="font-weight:600;font-size:.9rem">Dia da Reserva vs Dia do Voo</div>
        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">
          <span style="display:flex;align-items:center;gap:5px;font-size:.75rem;color:#94a3b8">
            <span style="display:inline-block;width:12px;height:12px;background:rgba(99,102,241,.65);border-radius:2px"></span><span id="fulfil-leg-book">Reservas feitas (PAX)</span>
          </span>
          <span style="display:flex;align-items:center;gap:5px;font-size:.75rem;color:#94a3b8">
            <span style="display:inline-block;width:22px;height:2px;background:#06b6d4;border-radius:2px"></span><span id="fulfil-leg-fulf">PAX Fulfilments</span>
          </span>
          <div style="display:flex;gap:4px">
            <button onclick="setFulfilMetrica('pax')" id="fulfil-btn-pax" class="tab-btn active" style="padding:3px 10px;font-size:.72rem">PAX</button>
            <button onclick="setFulfilMetrica('bk')"  id="fulfil-btn-bk"  class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Bookings</button>
          </div>
          <div style="display:flex;gap:4px">
            <button onclick="setFulfilView('dia')"    id="fulfil-btn-dia"    class="tab-btn active" style="padding:3px 10px;font-size:.72rem">Dia</button>
            <button onclick="setFulfilView('semana')" id="fulfil-btn-semana" class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Semana</button>
            <button onclick="setFulfilView('mes')"    id="fulfil-btn-mes"    class="tab-btn"        style="padding:3px 10px;font-size:.72rem">Mês</button>
          </div>
        </div>
      </div>
      <canvas id="chartBookingVsFulfilment" height="200"></canvas>
    </div>
  </div>

  <!-- Heatmap: mês da reserva × mês do voo -->
  <div class="card mb-5">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem">📅 Quando Reservaram → Para Qual Mês Voaram?</div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <div style="display:flex;gap:4px">
          <button onclick="setHeatModo('bookings')" id="heat-modo-bookings" class="tab-btn active" style="padding:3px 10px;font-size:.72rem">Bookings</button>
          <button onclick="setHeatModo('pax')"      id="heat-modo-pax"      class="tab-btn"        style="padding:3px 10px;font-size:.72rem">PAX</button>
        </div>
        <span class="badge badge-gray" id="heatmap-badge">linhas = mês da reserva · colunas = mês do voo · cor = volume</span>
        <button id="heatmap-toggle" onclick="toggleCard('heatmap-body','heatmap-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
      </div>
    </div>
    <div id="heatmap-body" style="overflow-x:auto">
      <div id="heatmap-container"></div>
    </div>
  </div>

  <!-- Público: Top Países -->
  <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-5">
    <div class="card">
      <div class="flex items-center justify-between flex-wrap gap-2" style="margin-bottom:16px">
        <div style="font-weight:600;font-size:.9rem">🌍 Público — Top Países</div>
        <button id="paises-toggle" onclick="toggleCard('paises-body-wrap','paises-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
      </div>
      <div id="paises-body-wrap" style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>País</th>
            <th style="text-align:right">Bookings</th>
            <th style="text-align:right">PAX</th>
            <th style="text-align:right">Receita</th>
            <th style="text-align:right">% Bookings</th>
          </tr></thead>
          <tbody id="paises-body"></tbody>
        </table>
        <div id="paises-nota" style="font-size:.7rem;color:var(--sub);margin-top:10px"></div>
      </div>
    </div>
    <div class="card">
      <div class="flex items-center justify-between flex-wrap gap-2" style="margin-bottom:16px">
        <div style="font-weight:600;font-size:.9rem">🏆 Maiores Clientes (por receita)</div>
        <button id="clientes-toggle" onclick="toggleCard('clientes-body','clientes-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
      </div>
      <div id="clientes-body" style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>Cliente</th>
            <th>País</th>
            <th style="text-align:right">Bookings</th>
            <th style="text-align:right">PAX</th>
            <th style="text-align:right">Total Gasto</th>
          </tr></thead>
          <tbody id="top-clientes-body"></tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- Vendedores Internos -->
  <div class="card mb-5">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem">🧑‍💼 Vendedores Internos</div>
      <span class="badge badge-gray">reservas com fonte INTERNAL, por quem criou no Rezdy</span>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead><tr>
          <th>Vendedor</th>
          <th style="text-align:right">Bookings</th>
          <th style="text-align:right">PAX</th>
          <th style="text-align:right">Receita</th>
          <th style="text-align:right">Ticket Médio</th>
          <th style="text-align:right">% dos Internos</th>
          <th style="text-align:right">Cancelados</th>
          <th style="text-align:right">On Hold</th>
        </tr></thead>
        <tbody id="vendedores-body"></tbody>
      </table>
    </div>
  </div>

  <!-- Performance dos Vendedores (pax, ticket, extras, FOC) -->
  <style>#vend-perf td {{ white-space:nowrap; }}</style>
  <div class="card mb-5" id="vend-perf">
    <div class="flex items-center justify-between flex-wrap gap-2" style="cursor:pointer" onclick="toggleVendPerf()">
      <div style="font-weight:600;font-size:.9rem"><span id="vend-perf-seta" style="display:inline-block;width:14px">▼</span> 📊 Performance dos Vendedores — Extras &amp; Free of Charge</div>
      <span class="badge badge-gray">só CONFIRMED · data de criação · clique para minimizar</span>
    </div>
    <div id="vend-perf-body" style="margin-top:16px">
      <div class="grid grid-cols-2 md:grid-cols-6 gap-3 mb-4">
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Bookings</div><div class="kpi-val" id="vp-bk">—</div><div class="kpi-delta" id="vp-bk-sub"></div></div>
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Pax / booking</div><div class="kpi-val" id="vp-pxbk">—</div><div class="kpi-delta">média do período</div></div>
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Vendas totais</div><div class="kpi-val" id="vp-vendas" style="color:var(--green);font-size:1.2rem">—</div><div class="kpi-delta" id="vp-vendas-sub"></div></div>
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Ticket médio</div><div class="kpi-val" id="vp-ticket" style="font-size:1.2rem">—</div><div class="kpi-delta">por booking</div></div>
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Extras / pax</div><div class="kpi-val" id="vp-expax" style="color:var(--cyan);font-size:1.2rem">—</div><div class="kpi-delta" id="vp-expax-sub"></div></div>
        <div class="card" style="background:var(--surface2)"><div class="kpi-label">Free of Charge</div><div class="kpi-val" id="vp-foc" style="color:var(--amber);font-size:1.2rem">—</div><div class="kpi-delta" id="vp-foc-sub"></div></div>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>Vendedor</th>
            <th style="text-align:right">Bookings</th>
            <th style="text-align:right">PAX</th>
            <th style="text-align:right">Pax/booking</th>
            <th style="text-align:right">Vendas</th>
            <th style="text-align:right">Ticket médio</th>
            <th style="text-align:right">Extras</th>
            <th style="text-align:right">Extras/pax</th>
            <th style="text-align:right">FOC (R$)</th>
            <th style="text-align:right">Bookings c/ FOC</th>
            <th style="text-align:right">FOC %</th>
            <th style="text-align:right">Cupom</th>
            <th>Cupom utilizado</th>
            <th style="text-align:right">Líquido</th>
          </tr></thead>
          <tbody id="vend-perf-tbody"></tbody>
        </table>
      </div>
      <div class="flex items-center justify-between flex-wrap gap-2" style="margin-top:22px;margin-bottom:8px">
        <div style="font-weight:600;font-size:.85rem">🎒 Por Extra <span style="font-weight:400;color:var(--sub);font-size:.72rem">— reservas que incluíram cada extra</span></div>
        <select id="vend-perf-extra-vend" onchange="renderVendPerf(currentFrom, currentTo)" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:5px 10px;font-size:.8rem">
          <option value="">Todos vendedores</option>
        </select>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>Extra</th>
            <th style="text-align:right">Extras</th>
            <th style="text-align:right">Extras/pax</th>
            <th style="text-align:right">FOC (R$)</th>
            <th style="text-align:right">Bookings c/ FOC</th>
            <th style="text-align:right">FOC %</th>
            <th style="text-align:right">Cupom</th>
            <th>Cupom utilizado</th>
            <th style="text-align:right">Líquido</th>
          </tr></thead>
          <tbody id="vend-perf-extra-tbody"></tbody>
        </table>
      </div>
      <div style="font-size:.7rem;color:var(--sub);margin-top:10px">FOC = pagamentos tipo FREE no Rezdy (cortesias de GoPro/360/SSP, "desconto pra fechar", collabs, upgrades). Vendas = valor bruto da reserva. Líquido = vendas − FOC − cupom. Em "Por Extra", Extras = valor só daquele extra; Extras/pax = esse valor ÷ pax das reservas que o incluíram; FOC, cupom e líquido são das reservas inteiras que incluíram o extra (uma reserva com 2 extras aparece nas 2 linhas, por isso as linhas não somam o total).</div>
    </div>
  </div>

  <div class="card mb-5">
    <div style="font-weight:600;font-size:.9rem;margin-bottom:16px">Por Produto <span id="prod-periodos" style="font-weight:400;color:var(--sub);font-size:.75rem"></span></div>
    <div style="overflow-x:auto">
      <table>
        <thead><tr><th>Produto</th>
          <th style="text-align:right">Confirmadas</th><th style="text-align:right">Ant.</th><th style="text-align:right">Var.</th>
          <th style="text-align:right">Receita</th><th style="text-align:right">Ant.</th><th style="text-align:right">Var.</th>
          <th style="text-align:right">Ticket médio</th><th style="text-align:right">Var.</th></tr></thead>
        <tbody id="prod-body"></tbody>
      </table>
    </div>
  </div>

  <!-- ── Voos Confirmados via Cupom (dinâmico) ──────────────────────────── -->
  <div class="card mb-5" id="cupom-section">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <div class="flex items-center gap-3">
        <div style="font-weight:600;font-size:.9rem">Voos Confirmados via Cupom</div>
        <span class="badge badge-blue" id="cupom-count">—</span>
      </div>
      <button id="cupom-section-toggle" onclick="toggleCard('cupom-section-body','cupom-section-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
    </div>

    <div id="cupom-section-body">
    <div id="cupom-vazio" style="display:none;color:#94a3b8;font-size:.85rem;padding:8px 0">
      Nenhum voo confirmado com cupom no período selecionado.
    </div>

    <div id="cupom-tabelas">
      <div style="font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em;margin-bottom:8px">Status por cupom</div>
      <div style="overflow-x:auto;margin-bottom:20px">
        <table>
          <thead><tr>
            <th>Cupom</th>
            <th style="text-align:right">✅ Confirmados</th>
            <th style="text-align:right">❌ Abandonados</th>
            <th style="text-align:right">🚫 Cancelados</th>
            <th style="text-align:right">Total</th>
            <th style="text-align:right">Taxa Conv.</th>
          </tr></thead>
          <tbody id="cupom-status-body"></tbody>
        </table>
      </div>

      <div style="font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em;margin-bottom:8px">Resumo por cupom (confirmados)</div>
      <div style="overflow-x:auto;margin-bottom:20px">
        <table>
          <thead><tr>
            <th>Cupom</th>
            <th style="text-align:right">Voos Conf.</th>
            <th style="text-align:right">Receita Total</th>
            <th style="text-align:right">Ticket Médio</th>
            <th>Produto Principal</th>
          </tr></thead>
          <tbody id="cupom-resumo-body"></tbody>
        </table>
      </div>

      <div style="font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em;margin-bottom:8px">Detalhe por voo</div>
      <div style="display:flex;gap:10px;align-items:flex-start;flex-wrap:wrap;margin-bottom:12px">
        <select id="cupom-detail-filter-fonte" onchange="renderCupons(currentFrom, currentTo)" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:5px 10px;font-size:.8rem">
          <option value="">Todas as fontes</option>
          <option value="ONLINE">Online</option>
          <option value="INTERNAL">Interno</option>
        </select>
        <!-- Multi-select pills de cupons -->
        <div style="display:flex;flex-direction:column;gap:6px;flex:1;min-width:240px">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span style="font-size:.75rem;color:#94a3b8;white-space:nowrap">Selecionar cupons:</span>
            <div id="cupom-pills" style="display:flex;flex-wrap:wrap;gap:5px"></div>
            <button onclick="clearCupomSel()" id="cupom-clear-btn" style="display:none;background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:3px 10px;font-size:.73rem;cursor:pointer">✕ Limpar</button>
          </div>
          <div id="cupom-all-pills" style="display:flex;flex-wrap:wrap;gap:5px"></div>
        </div>
      </div>

      <!-- Painel de comparação (aparece quando 2+ cupons selecionados) -->
      <div id="cupom-comparar" style="display:none;margin-bottom:20px">
        <div style="font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em;margin-bottom:8px">⚖️ Comparação entre cupons selecionados</div>
        <div style="overflow-x:auto;margin-bottom:14px">
          <table id="cupom-comparar-table">
            <thead><tr id="cupom-comparar-head"></tr></thead>
            <tbody id="cupom-comparar-body"></tbody>
          </table>
        </div>
        <canvas id="chartCupomComparacao" height="120"></canvas>
      </div>

      <div style="overflow-x:auto">
        <table>
          <thead><tr>
            <th>Nº Pedido</th><th>Cupom</th><th>Produto</th>
            <th style="text-align:right">Pax</th>
            <th style="text-align:right">Valor</th>
            <th>Reservado</th><th>Voo</th><th>Fonte</th><th>Cliente</th>
          </tr></thead>
          <tbody id="cupom-detail-body"></tbody>
        </table>
      </div>
    </div>
    </div><!-- /cupom-section-body -->
  </div>

  <!-- ── Últimas Reservas ────────────────────────────────────────────────── -->
  <div class="card">
    <div class="flex items-center justify-between mb-3 flex-wrap gap-2">
      <div style="font-weight:600;font-size:.9rem">Últimas Reservas <span class="badge badge-gray" id="book-count"></span></div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <input type="search" id="book-search" placeholder="🔍 Buscar nº ou produto…" oninput="debounce(()=>renderBookings(currentFrom,currentTo),250)()" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:5px 10px;font-size:.8rem;width:180px;outline:none">
        <select id="book-filter-status" onchange="renderBookings(currentFrom, currentTo)" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:5px 10px;font-size:.8rem">
          <option value="CONFIRMED" selected>Confirmados</option>
        </select>
        <select id="book-filter-vendedor" onchange="renderBookings(currentFrom, currentTo)" style="background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:5px 10px;font-size:.8rem">
          <option value="">Todos vendedores</option>
        </select>
        <button onclick="exportCSV()" title="Exportar CSV" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">⬇ CSV</button>
        <button id="book-section-toggle" onclick="toggleCard('book-section-body','book-section-toggle')" style="background:var(--surface2);border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:4px 12px;font-size:.75rem;cursor:pointer">▲ Minimizar</button>
      </div>
    </div>
    <div id="book-section-body" style="overflow-x:auto">
      <table>
        <thead><tr>
          <th>Nº Pedido</th><th>Status</th><th>Produto</th>
          <th style="text-align:right">PAX</th>
          <th style="text-align:right">Valor</th>
          <th>Reservado em</th><th>Voo em</th>
          <th>Fonte</th><th>País</th><th>Cliente (interno)</th><th>Vendedor</th><th>Comentários</th>
        </tr></thead>
        <tbody id="book-body"></tbody>
      </table>
    </div>
  </div>

</div><!-- /tab-rezdy -->




<!-- ═══════════════════════════ COMPARATIVO MENSAL ═══════════════════════ -->
<div id="tab-comparativo" class="tab-content pt-3" style="display:none"><div id="cmpm-root"></div></div>

</main>

<footer class="border-t" style="border-color:var(--border);padding:20px 24px;text-align:center;font-size:.73rem;color:var(--sub)">
  Vertical Rio Marketing Dashboard · Meta Ads Graph API + Rezdy API · {atualizado_em}
</footer>

<!-- ═══════════════════════════ DATA ══════════════════════════════════════ -->
<script>
const META_DATA    = {meta_json};
const REZDY_DATA   = {rezdy_json};
const CAMPS_DIARIO = {camps_diario_json};
const BOOKINGS     = {bookings_json};
const BOOKINGS_VEND_EXTRA = {bookings_vend_extra_json};
const HEATMAP      = {heatmap_json};
const CRIATIVOS_PERIODOS = {criativos_json};
const IG_DATA      = {ig_json};
const VOOS_CUPOM   = {voos_cupom_json};
const ORGANICO     = {organico_json};
const CUPOM_STATUS = {cupom_status_json};
const HOJE         = "{hoje_str}";
const D30_FROM     = "{d30_str}";
const D90_FROM     = "{d90_str}";

// ─── Datas: limites do calendário e utilitários ──────────────────────────────
// O calendário vai até o último voo já reservado, para ver reservas de meses futuros
const MAX_VOO     = BOOKINGS.reduce((m, b) => b.t && b.t > m ? b.t : m, HOJE);
const MIN_RESERVA = BOOKINGS.reduce((m, b) => b.d && b.d < m ? b.d : m, HOJE);
const MESES_PT    = ['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
const _isoLocal   = d => d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0');
const addDias     = (s, n) => {{ const d = new Date(s + 'T12:00:00'); d.setDate(d.getDate() + n); return _isoLocal(d); }};
const addMeses    = (s, n) => {{ const [y, m, d] = s.split('-').map(Number); return _isoLocal(new Date(y, m - 1 + n, d, 12)); }};
const ultimoDia   = s => {{ const [y, m] = s.split('-').map(Number); return _isoLocal(new Date(y, m, 0, 12)); }};
const addAnos     = (s, n) => {{ const md = s.slice(5); return (+s.slice(0,4) + n) + '-' + (md === '02-29' ? '02-28' : md); }};
const nDiasEntre  = (a, b) => Math.round((new Date(b + 'T12:00:00') - new Date(a + 'T12:00:00')) / 86400000) + 1;
const ANNOTATIONS = {annotations_json};
let currentFrom = D30_FROM, currentTo = HOJE;

// ─── Helpers ──────────────────────────────────────────────────────────────────
const fBRL = v => 'R$ ' + Number(v).toLocaleString('pt-BR',{{minimumFractionDigits:2,maximumFractionDigits:2}});
const fN   = v => Math.round(v).toLocaleString('pt-BR');
const fPct = v => Number(v).toFixed(2) + '%';
const fDate = d => d && d.length >= 10 ? d.slice(8)+'-'+d.slice(5,7)+'-'+d.slice(0,4) : (d||'—');
const fAxis = d => d && d.length >= 10 ? d.slice(8)+'-'+d.slice(5,7) : d;

// XSS-safe: escapa HTML para uso em innerHTML
const escHtml = s => String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

// Debounce: evita re-render a cada tecla
function debounce(fn, ms) {{
  let t; return (...args) => {{ clearTimeout(t); t = setTimeout(()=>fn(...args), ms); }};
}}

// Delta KPI: retorna HTML de variação vs período anterior
// goodDir: 1 = ↑ é bom (receita), -1 = ↓ é bom (CPC, CPA)
function fDelta(cur, prev, goodDir=1) {{
  if (!prev || prev === 0) return '';
  const pct = (cur - prev) / prev * 100;
  const up  = pct >= 0;
  const good = goodDir === 1 ? up : !up;
  const color = good ? 'var(--green)' : 'var(--red)';
  const arrow = up ? '↑' : '↓';
  return `<span style="color:${{color}}">${{arrow}} ${{Math.abs(pct).toFixed(1)}}% vs ant.</span>`;
}}

function setText(id, val) {{
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}}

function setHtml(id, val) {{
  const el = document.getElementById(id);
  if (el) el.innerHTML = val;
}}

// ─── Menu de atualização (links para o GitHub Actions) ─────────────────────────
function toggleRefreshMenu(ev) {{
  if (ev) ev.stopPropagation();
  const menu = document.getElementById('refresh-menu');
  if (menu) menu.style.display = (menu.style.display === 'block') ? 'none' : 'block';
}}
document.addEventListener('click', (ev) => {{
  const menu = document.getElementById('refresh-menu');
  const btn = document.getElementById('refresh-btn');
  if (menu && menu.style.display === 'block' && !menu.contains(ev.target) && ev.target !== btn) {{
    menu.style.display = 'none';
  }}
}});

// ─── Tab switching ────────────────────────────────────────────────────────────
let _igInited = false;
function switchTab(tab, btn) {{
  document.querySelectorAll('.tab-content').forEach(el => el.style.display = 'none');
  document.querySelectorAll('.tab-btn').forEach(el => el.classList.remove('active'));
  document.getElementById('tab-' + tab).style.display = 'block';
  if (btn) btn.classList.add('active');
}}

// ─── Chart registry ───────────────────────────────────────────────────────────
const charts = {{}};
Chart.defaults.color = '#94a3b8';
Chart.defaults.borderColor = '#334155';

// ─── Anotações (marcadores manuais nos gráficos diários da Rezdy) ─────────────
function vrLoadLocalAnnotations() {{
  try {{ return JSON.parse(localStorage.getItem('vr_local_annotations') || '[]'); }}
  catch (e) {{ return []; }}
}}
function vrSaveLocalAnnotations(list) {{
  localStorage.setItem('vr_local_annotations', JSON.stringify(list));
}}
let ANNOTATIONS_ALL = ANNOTATIONS.concat(vrLoadLocalAnnotations().map(a => ({{...a, local: true}})));

function vrAnnotationBucketKey(dateStr, view) {{
  if (view === 'semana') {{
    const d = new Date(dateStr + 'T12:00:00');
    d.setDate(d.getDate() - d.getDay());
    return d.toISOString().slice(0, 10);
  }}
  if (view === 'mes') return dateStr.slice(0, 7);
  return dateStr;
}}
function vrGetAnnotationMarkers(rDays) {{
  const idxByKey = {{}};
  rDays.forEach((d, i) => {{ idxByKey[d.data] = i; }});
  const out = [];
  ANNOTATIONS_ALL.forEach(a => {{
    const key = vrAnnotationBucketKey(a.date, _rezdyView);
    if (Object.prototype.hasOwnProperty.call(idxByKey, key)) {{
      out.push({{ index: idxByKey[key], note: a, color: a.local ? '#818cf8' : '#f59e0b' }});
    }}
  }});
  return out;
}}
function vrEscapeHtml(s) {{
  return String(s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}
function vrShowAnnotationPopup(e, note) {{
  let pop = document.getElementById('vrAnnPopup');
  if (!pop) {{
    pop = document.createElement('div');
    pop.id = 'vrAnnPopup';
    pop.style.cssText = 'position:fixed;z-index:9999;max-width:280px;background:#0f172a;border:1px solid #334155;border-radius:10px;padding:12px 14px;font-size:13px;line-height:1.45;color:#e2e8f0;box-shadow:0 12px 30px rgba(0,0,0,.5);display:none';
    document.body.appendChild(pop);
    document.addEventListener('click', ev => {{
      if (pop.style.display !== 'none' && !pop.contains(ev.target) && !ev.target.closest('canvas')) pop.style.display = 'none';
    }}, true);
  }}
  const [y, m, d] = note.date.split('-');
  pop.innerHTML = `<div style="font-weight:700;margin-bottom:4px;color:${{note.local ? '#818cf8' : '#f59e0b'}}">📌 ${{d}}/${{m}}/${{y}}</div><div>${{vrEscapeHtml(note.text)}}</div>` +
    (note.local ? '<div style="margin-top:6px;font-size:11px;color:#94a3b8">Anotação local — só visível neste navegador</div>' : '');
  pop.style.display = 'block';
  pop.style.left = Math.min(e.clientX + 12, window.innerWidth - 296) + 'px';
  pop.style.top  = Math.min(e.clientY + 12, window.innerHeight - 100) + 'px';
}}
Chart.register({{
  id: 'vrAnnotations',
  afterDraw(chart, args, opts) {{
    const markers = (opts && opts.markers) || [];
    if (!markers.length) return;
    const {{ ctx, chartArea, scales }} = chart;
    if (!chartArea) return;
    ctx.save();
    chart._vrAnnHitboxes = [];
    markers.forEach(mk => {{
      const x = scales.x.getPixelForValue(mk.index);
      if (isNaN(x) || x < chartArea.left || x > chartArea.right) return;
      ctx.beginPath();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = mk.color;
      ctx.lineWidth = 1.5;
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.fillStyle = mk.color;
      ctx.arc(x, chartArea.top - 1, 5, 0, Math.PI * 2);
      ctx.fill();
      chart._vrAnnHitboxes.push({{ x, y: chartArea.top - 1, r: 8, note: mk.note }});
    }});
    ctx.restore();
  }}
}});
function vrBindAnnotationClicks(canvasId) {{
  const canvas = document.getElementById(canvasId);
  if (!canvas || canvas.dataset.vrAnnBound) return;
  canvas.dataset.vrAnnBound = '1';
  canvas.addEventListener('click', e => {{
    const chart = charts[canvasId];
    if (!chart || !chart._vrAnnHitboxes) return;
    const pos = Chart.helpers.getRelativePosition(e, chart);
    const hit = chart._vrAnnHitboxes.find(h => Math.hypot(h.x - pos.x, h.y - pos.y) <= h.r + 4);
    if (hit) {{ e.stopPropagation(); vrShowAnnotationPopup(e, hit.note); }}
  }});
}}
function vrRefreshAnnotatedCharts() {{
  ANNOTATIONS_ALL = ANNOTATIONS.concat(vrLoadLocalAnnotations().map(a => ({{...a, local: true}})));
  if (typeof setRezdyView === 'function') setRezdyView(_rezdyView);
}}

function makeChart(id, config) {{
  const ctx = document.getElementById(id);
  if (!ctx) return null;
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart(ctx, config);
  return charts[id];
}}

function updateChart(id, labels, datasetsData) {{
  const c = charts[id];
  if (!c) return;
  c.data.labels = labels;
  datasetsData.forEach((data, i) => {{ c.data.datasets[i].data = data; }});
  c.update('none');
}}

// ─── Chart builders ───────────────────────────────────────────────────────────
let _metaView = 'dia';
let _metaDays = [];

function aggregateMetaDays(mDays, view) {{
  if (view === 'dia') return mDays;
  const agg = {{}};
  for (const d of mDays) {{
    let key;
    if (view === 'semana') {{
      const dt = new Date(d.data + 'T12:00:00');
      dt.setDate(dt.getDate() - dt.getDay());
      key = dt.toISOString().slice(0,10);
    }} else {{
      key = d.data.slice(0,7);
    }}
    if (!agg[key]) agg[key] = {{data:key, gasto:0, cliques:0}};
    agg[key].gasto   += (d.gasto||0);
    agg[key].cliques += (d.cliques||0);
  }}
  return Object.values(agg).sort((a,b)=>a.data.localeCompare(b.data))
    .map(d => ({{...d, gasto: Math.round(d.gasto*100)/100}}));
}}

function setMetaView(view) {{
  _metaView = view;
  document.querySelectorAll('.meta-view-btn').forEach(btn => {{
    btn.classList.toggle('active', btn.classList.contains('meta-view-btn-' + view));
  }});
  const t = {{dia:'Diários', semana:'Semanais', mes:'Mensais'}}[view];
  document.querySelectorAll('.meta-view-title').forEach(el => el.textContent = 'Gasto & Cliques ' + t);
  buildMetaDiario('chartMetaDiario',  _metaDays);
  buildMetaDiario('chartMetaDiario2', _metaDays);
}}

function buildMetaDiario(canvasId, mDaysRaw) {{
  const mDays = aggregateMetaDays(mDaysRaw, _metaView);
  const labels = mDays.map(d => _metaView === 'mes' ? d.data : (_metaView === 'semana' ? 'Sem ' + fAxis(d.data) : fAxis(d.data)));
  makeChart(canvasId, {{
    type: 'bar',
    data: {{
      labels,
      datasets: [
        {{ label:'Gasto (R$)', data:mDays.map(d=>d.gasto), backgroundColor:'rgba(99,102,241,.7)', borderRadius:3, yAxisID:'y', order:2 }},
        {{ label:'Cliques', data:mDays.map(d=>d.cliques), type:'line', borderColor:'#06b6d4', backgroundColor:'rgba(6,182,212,.1)', fill:true, tension:0.4, pointRadius:2, yAxisID:'y1', order:1 }},
      ]
    }},
    options:{{
      responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}}},
      scales:{{
        y:{{position:'left', grid:{{color:'rgba(51,65,85,.4)'}}, ticks:{{callback:v=>'R$'+v.toLocaleString('pt-BR')}}}},
        y1:{{position:'right', grid:{{drawOnChartArea:false}}}},
        x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:12}}}}
      }}
    }}
  }});
}}

let _rezdyView = 'dia';
let _rezdyDays = [];

function aggregateRezdyDays(rDays, view) {{
  if (view === 'dia') return rDays;
  const agg = {{}};
  for (const d of rDays) {{
    let key;
    if (view === 'semana') {{
      const dt = new Date(d.data + 'T12:00:00');
      dt.setDate(dt.getDate() - dt.getDay());
      key = dt.toISOString().slice(0,10);
    }} else {{
      key = d.data.slice(0,7);
    }}
    if (!agg[key]) agg[key] = {{data:key, confirmadas:0, abandonadas:0, on_hold:0, cancelled:0, outras:0, receita:0}};
    agg[key].confirmadas += d.confirmadas;
    agg[key].abandonadas += d.abandonadas;
    agg[key].on_hold      += (d.on_hold||0);
    agg[key].cancelled    += (d.cancelled||0);
    agg[key].outras      += (d.outras||0);
    agg[key].receita     += d.receita;
  }}
  return Object.values(agg).sort((a,b)=>a.data.localeCompare(b.data));
}}

function setRezdyView(view) {{
  _rezdyView = view;
  const _rt = {{dia:'Bookings Dia & Fulfilments Dia', semana:'Bookings & Fulfilments por Semana', mes:'Bookings & Fulfilments por Mês'}}[view];
  document.querySelectorAll('.rezdy-view-title').forEach(el => el.textContent = _rt);
  document.querySelectorAll('.rezdy-view-btn').forEach(btn => {{
    const isActive = btn.classList.contains('rezdy-view-btn-' + view);
    btn.classList.toggle('active', isActive);
  }});
  const agg = aggregateRezdyDays(_rezdyDays, view);
  buildRezdyDiario('chartRezdyDiario',  agg);
  buildRezdyStatusDiario('chartRezdyStatusDiario', agg);
}}

function buildRezdyDiario(canvasId, rDays) {{
  const labelFmt = d => _rezdyView === 'mes' ? d.data : fAxis(d.data);

  // Fulfilments por bucket (tour date) — usa BOOKINGS global (só CONFIRMED)
  const bucket = date => {{
    if (_rezdyView === 'semana') {{
      const d = new Date(date + 'T12:00:00');
      d.setDate(d.getDate() - d.getDay());
      return d.toISOString().slice(0,10);
    }}
    if (_rezdyView === 'mes') return date.slice(0,7);
    return date;
  }};
  // usa as datas diárias reais (no semanal/mensal rDays traz chaves agregadas, ex.: '2026-11')
  const _raw = (_rezdyDays && _rezdyDays.length) ? _rezdyDays : rDays;
  const from = _raw.length ? _raw[0].data : '';
  const to   = _raw.length ? _raw[_raw.length-1].data : '';
  const fulfMap = {{}};
  for (const b of BOOKINGS) {{
    if (b.t && b.t >= from && b.t <= to) {{
      const k = bucket(b.t);
      fulfMap[k] = (fulfMap[k]||0) + 1;
    }}
  }}

  makeChart(canvasId, {{
    type:'bar',
    data:{{
      labels: rDays.map(labelFmt),
      datasets:[
        {{label:'Bookings Dia', data:rDays.map(d=>d.confirmadas), backgroundColor:'rgba(34,197,94,.75)', borderRadius:3, order:2}},
        {{label:'Fulfilments Dia', data:rDays.map(d=>fulfMap[d.data]||0),
          type:'line', borderColor:'#06b6d4', backgroundColor:'rgba(6,182,212,.12)',
          fill:true, tension:0.4, pointRadius:2, borderWidth:2, order:1}},
      ]
    }},
    options:{{
      responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}, vrAnnotations:{{markers:vrGetAnnotationMarkers(rDays)}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:14}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true,ticks:{{stepSize:1}}}}}}
    }}
  }});
  vrBindAnnotationClicks(canvasId);
}}

function buildRezdyReceita(canvasId, rDays) {{
  const labelFmt = d => _rezdyView === 'mes' ? d.data : fAxis(d.data);
  makeChart(canvasId, {{
    type:'line',
    data:{{
      labels: rDays.map(labelFmt),
      datasets:[{{label:'Receita Confirmada (R$)', data:rDays.map(d=>d.receita), borderColor:'#22c55e', backgroundColor:'rgba(34,197,94,.1)', fill:true, tension:0.4, pointRadius:2}}]
    }},
    options:{{
      responsive:true,
      plugins:{{legend:{{labels:{{boxWidth:12}}}},tooltip:{{callbacks:{{label:ctx=>fBRL(ctx.raw)}}}}, vrAnnotations:{{markers:vrGetAnnotationMarkers(rDays)}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:14}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},ticks:{{callback:v=>'R$'+v.toLocaleString('pt-BR')}}}}}}
    }}
  }});
  vrBindAnnotationClicks(canvasId);
}}

function buildRezdyStatusDiario(canvasId, rDays) {{
  const labelFmt = d => _rezdyView === 'mes' ? d.data : fAxis(d.data);
  makeChart(canvasId, {{
    type:'bar',
    data:{{
      labels: rDays.map(labelFmt),
      datasets:[
        {{label:'Confirmados', data:rDays.map(d=>d.confirmadas), backgroundColor:'rgba(34,197,94,.75)', borderRadius:3, stack:'s'}},
        {{label:'Abandonados', data:rDays.map(d=>d.abandonadas), backgroundColor:'rgba(239,68,68,.75)', borderRadius:3, stack:'s'}},
        {{label:'On Hold',     data:rDays.map(d=>d.on_hold||0),  backgroundColor:'rgba(245,158,11,.75)', borderRadius:3, stack:'s'}},
        {{label:'Cancelados',  data:rDays.map(d=>d.cancelled||0),backgroundColor:'rgba(148,163,184,.75)', borderRadius:3, stack:'s'}},
        {{label:'Outros',      data:rDays.map(d=>Math.max(0,(d.outras||0)-(d.on_hold||0)-(d.cancelled||0))), backgroundColor:'rgba(168,85,247,.6)', borderRadius:3, stack:'s'}},
      ]
    }},
    options:{{
      responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}, vrAnnotations:{{markers:vrGetAnnotationMarkers(rDays)}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:14}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true,ticks:{{stepSize:1}}}}}}
    }}
  }});
  vrBindAnnotationClicks(canvasId);
}}

let _fulfilView = 'dia';
let _fulfilFrom = '', _fulfilTo = '', _fulfilFTo = '';

// Fim do ciclo (26 de um mês a 25 do seguinte) que contém a data
function fimCiclo(s) {{
  let [y, m, d] = s.split('-').map(Number);
  if (d >= 26) {{ m++; if (m > 12) {{ m = 1; y++; }} }}
  return `${{y}}-${{String(m).padStart(2,'0')}}-25`;
}}

function setFulfilView(view) {{
  _fulfilView = view;
  ['dia','semana','mes'].forEach(v => {{
    const btn = document.getElementById('fulfil-btn-' + v);
    if (btn) btn.classList.toggle('active', v === view);
  }});
  buildBookingVsFulfilment('chartBookingVsFulfilment', _fulfilFrom, _fulfilTo, _fulfilFTo);
}}

let _fulfilMetrica = 'pax';
function setFulfilMetrica(m) {{
  _fulfilMetrica = m;
  ['pax','bk'].forEach(v => {{
    const btn = document.getElementById('fulfil-btn-' + v);
    if (btn) btn.classList.toggle('active', v === m);
  }});
  buildBookingVsFulfilment('chartBookingVsFulfilment', _fulfilFrom, _fulfilTo, _fulfilFTo);
}}

function buildBookingVsFulfilment(canvasId, from, to, fTo) {{
  _fulfilFrom = from; _fulfilTo = to; _fulfilFTo = fTo || to;
  const fimF = _fulfilFTo;

  const bucket = date => {{
    if (_fulfilView === 'dia') return date;
    if (_fulfilView === 'semana') {{
      const d = new Date(date + 'T12:00:00');
      d.setDate(d.getDate() - d.getDay());
      return d.toISOString().slice(0,10);
    }}
    return date.slice(0,7);
  }};

  const dispLabel = k => _fulfilView === 'mes' ? k : fAxis(k);

  const bookMap = {{}};
  const fulfMap = {{}};
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED') continue;
    const n = _fulfilMetrica === 'pax' ? (b.px || 1) : 1;
    if (b.d >= from && b.d <= to) {{ const k = bucket(b.d); bookMap[k] = (bookMap[k]||0) + n; }}
    if (b.t && b.t >= from && b.t <= fimF) {{ const k = bucket(b.t); fulfMap[k] = (fulfMap[k]||0) + n; }}
  }}

  const keys = [...new Set([...Object.keys(bookMap), ...Object.keys(fulfMap)])].sort();
  const pax = _fulfilMetrica === 'pax';
  const lblBook = pax ? 'Reservas feitas (PAX)' : 'Reservas feitas';
  const lblFulf = pax ? 'PAX Fulfilments' : 'Voos realizados';
  const lb = document.getElementById('fulfil-leg-book'); if (lb) lb.textContent = lblBook;
  const lf = document.getElementById('fulfil-leg-fulf'); if (lf) lf.textContent = lblFulf;

  makeChart(canvasId, {{
    type: 'bar',
    data: {{
      labels: keys.map(dispLabel),
      datasets: [
        {{ label:lblBook, data:keys.map(k=>bookMap[k]||0),
           backgroundColor:'rgba(99,102,241,.65)', borderRadius:3, order:2 }},
        {{ label:lblFulf, data:keys.map(k=>fulfMap[k]||0),
           type:'line', borderColor:'#06b6d4', backgroundColor:'rgba(6,182,212,.12)',
           fill:true, tension:0.4, pointRadius:2, borderWidth:2, order:1 }},
      ]
    }},
    options:{{
      responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{display:false}}}},
      scales:{{
        x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:16}}}},
        y:{{grid:{{color:'rgba(51,65,85,.4)'}}, beginAtZero:true, ticks:{{stepSize:1}}}}
      }}
    }}
  }});
}}

// ─── Bookings por Fonte ───────────────────────────────────────────────────────
let _fonteView = 'dia';
let _fonteFrom = '', _fonteTo = '';

function setFonteView(view) {{
  _fonteView = view;
  ['dia','semana','mes'].forEach(v => {{
    const btn = document.getElementById('fonte-btn-' + v);
    if (btn) {{ btn.classList.toggle('active', v === view); }}
  }});
  buildBookingsFonte(_fonteFrom, _fonteTo);
}}

function buildBookingsFonte(from, to) {{
  _fonteFrom = from; _fonteTo = to;
  const bk = BOOKINGS.filter(b => b.d >= from && b.d <= to && b.s === 'CONFIRMED');

  const bucket = (date) => {{
    if (_fonteView === 'dia')   return date;
    if (_fonteView === 'semana') {{
      const d = new Date(date + 'T12:00:00');
      const dow = d.getDay(); // 0=Sun
      d.setDate(d.getDate() - dow);
      return d.toISOString().slice(0,10);
    }}
    return date.slice(0,7);
  }};

  const agg = {{}};
  for (const b of bk) {{
    const k = bucket(b.d);
    if (!agg[k]) agg[k] = {{online:0, interno:0, outros:0}};
    const f = (b.f || '').toUpperCase();
    if (f === 'ONLINE')   agg[k].online++;
    else if (f === 'INTERNAL' || f === 'INTERNO') agg[k].interno++;
    else agg[k].outros++;
  }}

  const labels = Object.keys(agg).sort();
  const dispLabel = l => _fonteView === 'mes' ? l.slice(0,7) : fAxis(l);
  makeChart('chartBookingsFonte', {{
    type: 'bar',
    data: {{
      labels: labels.map(dispLabel),
      datasets: [
        {{ label:'Online',   data:labels.map(l=>agg[l].online),   backgroundColor:'rgba(99,102,241,.75)', borderRadius:3, stack:'s' }},
        {{ label:'Interno',  data:labels.map(l=>agg[l].interno),  backgroundColor:'rgba(34,197,94,.75)',  borderRadius:3, stack:'s' }},
        {{ label:'Outros',   data:labels.map(l=>agg[l].outros),   backgroundColor:'rgba(245,158,11,.6)',  borderRadius:3, stack:'s' }},
      ]
    }},
    options:{{
      responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:16}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true,ticks:{{stepSize:1}}}}}}
    }}
  }});
}}

// ─── Vendas por canal (rosca) — Online × Interno × GYG (Negotiated Rate) ──────
// Cores validadas para daltonismo (validador de paleta, superfície escura).
const CANAIS_VG = [
  {{ id:'online',  nome:'Online',                cor:'#6366f1' }},
  {{ id:'interno', nome:'Interno',               cor:'#16a34a' }},
  {{ id:'gyg',     nome:'GYG (Negotiated Rate)', cor:'#ec4899' }},
  {{ id:'outros',  nome:'Outros',                cor:'#64748b' }},
];
let _canalMetrica = 'receita';
let _canalPer = null;
function _canalDe(b) {{
  const f = (b.f || '').toUpperCase();
  if (f === 'MARKETPLACE_PREF_RATE' || /GYG/i.test(b.p || '')) return 'gyg';
  if (f === 'ONLINE') return 'online';
  if (f === 'INTERNAL') return 'interno';
  return 'outros';
}}
function setCanalMetrica(m) {{
  _canalMetrica = m;
  if (_canalPer) renderCanais(..._canalPer);
}}
function _aggCanais(from, to) {{
  const agg = {{}};
  CANAIS_VG.forEach(c => agg[c.id] = {{ receita:0, reservas:0 }});
  if (!from || !to) return agg;
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED' || b.d < from || b.d > to) continue;
    const a = agg[_canalDe(b)];
    a.receita += b.v || 0; a.reservas++;
  }}
  return agg;
}}
function renderCanais(from, to, pFrom, pTo) {{
  _canalPer = [from, to, pFrom, pTo];
  const met = _canalMetrica;
  const cur = _aggCanais(from, to), ant = _aggCanais(pFrom, pTo);
  const lista = CANAIS_VG.filter(c => c.id !== 'outros' || cur.outros.reservas || ant.outros.reservas);
  const soma = (agg, k) => lista.reduce((s, c) => s + agg[c.id][k], 0);
  const tCur = soma(cur, met), tAnt = soma(ant, met);
  const fmt = v => met === 'receita' ? fBRL(v) : fN(v);
  const pct = (v, t) => t ? (v / t * 100).toFixed(1).replace('.', ',') + '%' : '—';
  const fd = d => d ? d.slice(8,10) + '/' + d.slice(5,7) + '/' + d.slice(0,4) : '';
  const delta = (a, b) => {{
    if (!b) return a ? '<span style="color:var(--sub)">novo</span>' : '—';
    const d = (a / b - 1) * 100;
    const cor = d > 0.05 ? 'var(--green)' : d < -0.05 ? 'var(--red)' : 'var(--sub)';
    return `<span style="color:${{cor}}">${{d > 0 ? '▲ +' : d < 0 ? '▼ ' : ''}}${{d.toFixed(1).replace('.', ',')}}%</span>`;
  }};
  const tk = a => a.reservas ? fBRL(a.receita / a.reservas) : '—';
  document.querySelectorAll('.vg-canal-met').forEach(b => b.classList.toggle('on', b.dataset.met === met));
  const lbl = met === 'receita' ? 'receita total' : 'reservas confirmadas';
  setText('vg-canais-per', fd(from) + ' a ' + fd(to));
  setText('vg-canais-perAnt', pFrom ? fd(pFrom) + ' a ' + fd(pTo) : 'sem período de comparação');
  setText('vg-canais-total', fmt(tCur)); setText('vg-canais-total-lbl', lbl);
  setText('vg-canais-totalAnt', fmt(tAnt)); setText('vg-canais-total-lblAnt', lbl);
  const body = document.getElementById('vg-canais-body');
  if (body) {{
    const tot = (agg) => ({{ receita: soma(agg, 'receita'), reservas: soma(agg, 'reservas') }});
    const linha = (nome, a, b, cls) => `<tr${{cls ? ' class="' + cls + '"' : ''}}><td>${{nome}}</td>`
      + `<td class="r">${{fmt(a[met])}}</td><td class="r">${{pct(a[met], tCur)}}</td>`
      + `<td class="r">${{fmt(b[met])}}</td><td class="r">${{pct(b[met], tAnt)}}</td>`
      + `<td class="r">${{delta(a[met], b[met])}}</td><td class="r">${{tk(a)}}</td><td class="r">${{tk(b)}}</td></tr>`;
    body.innerHTML = lista.map(c => linha(`<span class="vg-canal-sw" style="background:${{c.cor}}"></span>${{c.nome}}`, cur[c.id], ant[c.id])).join('')
      + linha('Total', tot(cur), tot(ant), 'tot');
  }}
  const rosca = (id, agg, t) => makeChart(id, {{
    type: 'doughnut',
    data: {{
      labels: lista.map(c => c.nome),
      datasets: [{{ data: lista.map(c => agg[c.id][met]), backgroundColor: lista.map(c => c.cor),
                   borderColor: '#1e293b', borderWidth: 2, hoverOffset: 4 }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false, cutout: '68%',
      plugins: {{
        legend: {{ display: false }},
        tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.label}}: ${{met === 'receita' ? fBRL(ctx.parsed) : fN(ctx.parsed) + ' reservas'}} (${{pct(ctx.parsed, t)}})` }} }}
      }}
    }}
  }});
  rosca('chartCanais', cur, tCur);
  rosca('chartCanaisAnt', ant, tAnt);
}}

// ─── Valores recebidos por meio de pagamento (gateways do Rezdy) ─────────────
// Dados: data/comparacao.json (pagamentos de cada reserva confirmada, por tipo).
// FREE (cortesia/FOC), PROMO_CODE (cupom) e REFUND (estorno) não são recebimento.
const GATEWAYS_VG = {{ STRIPE: 'Stripe', PAYPAL: 'PayPal', REDE: 'Rede (maquininha, link e Pix)', GYG: 'GetYourGuide', PIX: 'Pix (gateway não informado)', CASH: 'Dinheiro', CARTAO: 'Cartão (gateway não informado)', OTHER: 'Outros' }};
const NAO_RECEBIDO_VG = {{ FREE:'Cortesia (FOC)', PROMO_CODE:'Cupom de desconto', REFUND:'Estornos' }};
let _pagDados = null, _pagCarregando = null;
function renderPagamentos(from, to) {{
  if (!_pagDados) {{
    _pagCarregando ||= fetch('data/comparacao.json?v=' + (typeof HOJE === 'string' ? HOJE : Date.now()), {{ cache:'no-cache' }})
      .then(r => {{ if (!r.ok) throw new Error(r.status); return r.json(); }})
      .then(j => {{ _pagDados = j; renderPagamentos(currentFrom, currentTo); }})
      .catch(() => {{ const b = document.getElementById('vg-pag-body');
        if (b) b.innerHTML = '<tr><td colspan="5" style="color:var(--sub)">Não foi possível carregar os pagamentos.</td></tr>'; }});
    return;
  }}
  const rec = {{}}, ped = {{}}, nao = {{}};
  for (const b of _pagDados.b) {{
    if (b[2] !== 'C' || b[1] < from || b[1] > to || !b[6]) continue;
    for (const [tipo, valor] of Object.entries(b[6])) {{
      if (NAO_RECEBIDO_VG[tipo]) {{ nao[tipo] = (nao[tipo] || 0) + valor; continue; }}
      const g = GATEWAYS_VG[tipo] ? tipo : 'OTHER';
      rec[g] = (rec[g] || 0) + valor; ped[g] = (ped[g] || 0) + 1;
    }}
  }}
  const lista = Object.keys(rec).sort((a, b) => rec[b] - rec[a]);
  const total = lista.reduce((s, g) => s + rec[g], 0);
  const max = lista.length ? rec[lista[0]] : 0;
  const pct = v => total ? (v / total * 100).toFixed(1).replace('.', ',') + '%' : '—';
  const body = document.getElementById('vg-pag-body');
  if (!body) return;
  body.innerHTML = !lista.length
    ? '<tr><td colspan="5" style="color:var(--sub)">Nenhum pagamento no período.</td></tr>'
    : lista.map(g => `<tr title="${{GATEWAYS_VG[g]}}: ${{fBRL(rec[g])}} (${{pct(rec[g])}}) em ${{fN(ped[g])}} pedidos">`
        + `<td>${{GATEWAYS_VG[g]}}</td>`
        + `<td><div class="vg-pag-tr"><div class="vg-pag-br" style="width:${{(rec[g] / max * 100).toFixed(1)}}%"></div></div></td>`
        + `<td class="r">${{fBRL(rec[g])}}</td><td class="r">${{pct(rec[g])}}</td><td class="r">${{fN(ped[g])}}</td></tr>`).join('')
      + `<tr class="tot"><td>Total recebido</td><td></td><td class="r">${{fBRL(total)}}</td><td class="r">100%</td><td></td></tr>`;
  const partes = Object.keys(NAO_RECEBIDO_VG).filter(t => nao[t]).map(t => `${{NAO_RECEBIDO_VG[t]}}: <b style="color:var(--text)">${{fBRL(nao[t])}}</b>`);
  setHtml('vg-pag-nao', partes.length ? 'Não entram no recebido · ' + partes.join(' · ') : '');
}}

// ─── Investimento Meta × Bookings ───────────────────────────────────────────
let _invView = 'semana';
let _invFrom = '', _invTo = '';

function setInvView(view) {{
  _invView = view;
  document.querySelectorAll('.inv-view-btn').forEach(btn => btn.classList.toggle('active', btn.classList.contains('inv-view-btn-' + view)));
  buildInvBookings(_invFrom, _invTo);
}}

function _pearson(xs, ys) {{
  const n = xs.length;
  if (n < 4) return null;
  const mx = xs.reduce((a,b)=>a+b,0)/n, my = ys.reduce((a,b)=>a+b,0)/n;
  let sxy=0, sxx=0, syy=0;
  for (let i=0;i<n;i++) {{ const dx=xs[i]-mx, dy=ys[i]-my; sxy+=dx*dy; sxx+=dx*dx; syy+=dy*dy; }}
  if (!sxx || !syy) return null;
  return sxy/Math.sqrt(sxx*syy);
}}

function _forcaCorr(r) {{
  if (r === null) return 'dados insuficientes';
  const a = Math.abs(r);
  const f = a >= .7 ? 'forte' : a >= .4 ? 'moderada' : a >= .2 ? 'fraca' : 'praticamente nula';
  return f + (a >= .2 ? (r > 0 ? ' positiva' : ' negativa') : '');
}}

function buildInvBookings(from, to) {{
  _invFrom = from; _invTo = to;
  const view = _invView;
  const tEl = document.getElementById('inv-title');
  if (tEl) tEl.textContent = 'Investimento Meta × Bookings (' + {{dia:'diário', semana:'semanal', mes:'mensal'}}[view] + ')';

  // limita ao intervalo em que existe dado de Meta
  const metaDias = META_DATA.diario.filter(d => d.data >= from && d.data <= to);
  if (!metaDias.length) {{
    makeChart('chartInvBookings', {{type:'bar', data:{{labels:[], datasets:[]}}}});
    setHtml('inv-stats', '');
    setHtml('inv-leitura', 'Sem dados de Meta Ads neste período.');
    return;
  }}
  const mFrom = metaDias[0].data, mTo = metaDias[metaDias.length-1].data;

  const bucket = date => {{
    if (view === 'dia') return date;
    if (view === 'semana') {{ const d = new Date(date + 'T12:00:00'); d.setDate(d.getDate() - d.getDay()); return d.toISOString().slice(0,10); }}
    return date.slice(0,7);
  }};
  const agg = {{}};
  const get = k => (agg[k] = agg[k] || {{gasto:0, online:0, total:0, dias:0}});
  for (const d of metaDias) {{ const o = get(bucket(d.data)); o.gasto += (d.gasto||0); o.dias++; }}
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED' || !b.d || b.d < mFrom || b.d > mTo) continue;
    const o = get(bucket(b.d));
    o.total++;
    if ((b.f||'').toUpperCase() === 'ONLINE') o.online++;
  }}
  const keys   = Object.keys(agg).sort();
  const gasto  = keys.map(k => Math.round(agg[k].gasto*100)/100);
  const online = keys.map(k => agg[k].online);
  const total  = keys.map(k => agg[k].total);
  const lbl = k => view === 'mes' ? k : (view === 'semana' ? 'Sem ' + fAxis(k) : fAxis(k));

  makeChart('chartInvBookings', {{
    type: 'bar',
    data: {{
      labels: keys.map(lbl),
      datasets: [
        {{ label:'Gasto Meta (R$)', data:gasto, backgroundColor:'rgba(99,102,241,.55)', borderRadius:3, yAxisID:'y', order:3 }},
        {{ label:'Bookings online', data:online, type:'line', borderColor:'#22c55e', backgroundColor:'#22c55e', tension:.3, pointRadius:3, yAxisID:'y1', order:1 }},
        {{ label:'Bookings total', data:total, type:'line', borderColor:'#f59e0b', backgroundColor:'#f59e0b', borderDash:[5,4], tension:.3, pointRadius:2, yAxisID:'y1', order:2 }},
      ]
    }},
    options: {{
      responsive:true, interaction:{{mode:'index', intersect:false}},
      plugins:{{
        legend:{{labels:{{boxWidth:12}}}},
        tooltip:{{callbacks:{{label: c => c.dataset.yAxisID === 'y' ? ' Gasto: ' + fBRL(c.parsed.y) : ' ' + c.dataset.label + ': ' + c.parsed.y}}}}
      }},
      scales:{{
        y:{{position:'left', beginAtZero:true, grid:{{color:'rgba(51,65,85,.4)'}}, ticks:{{callback:v=>'R$'+v.toLocaleString('pt-BR')}}, title:{{display:true, text:'Gasto'}}}},
        y1:{{position:'right', beginAtZero:true, grid:{{drawOnChartArea:false}}, title:{{display:true, text:'Bookings'}}}},
        x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:16}}}}
      }}
    }}
  }});

  // Estatísticas
  const soma = a => a.reduce((x,y)=>x+y,0);
  const sG = soma(gasto), sO = soma(online), sT = soma(total);
  // só períodos completos entram na correlação (semana/mês cortados distorcem)
  const diasNoBucket = k => view === 'dia' ? 1 : view === 'semana' ? 7 : new Date(+k.slice(0,4), +k.slice(5,7), 0).getDate();
  const idx = keys.map((k,i)=>i).filter(i => agg[keys[i]].dias >= diasNoBucket(keys[i]));
  const nInc = keys.length - idx.length;
  const cg = idx.map(i=>gasto[i]), co = idx.map(i=>online[i]), ct = idx.map(i=>total[i]);
  const rOn  = _pearson(cg, co);
  const rTot = _pearson(cg, ct);
  const rLag = cg.length > 4 ? _pearson(cg.slice(0,-1), co.slice(1)) : null;
  const unid = {{dia:'dia', semana:'semana', mes:'mês'}}[view];
  const fr = r => r === null ? '—' : r.toFixed(2).replace('.', ',');
  const card = (lab, val, sub, cor) => '<div style="background:var(--surface2);border-radius:10px;padding:10px 12px"><div class="kpi-label">' + lab + '</div><div style="font-size:1.15rem;font-weight:700;color:' + (cor||'var(--text)') + '">' + val + '</div><div style="font-size:.7rem;color:var(--sub)">' + sub + '</div></div>';
  setHtml('inv-stats',
    card('Correlação gasto × online', fr(rOn), _forcaCorr(rOn), 'var(--green)') +
    card('Correlação gasto × total', fr(rTot), _forcaCorr(rTot), 'var(--amber)') +
    card('Efeito com atraso', fr(rLag), 'gasto de um período × bookings online do seguinte', 'var(--cyan)') +
    card('Custo por booking online', sO ? fBRL(sG/sO) : '—', fBRL(sG) + ' ÷ ' + sO + ' · por booking total: ' + (sT ? fBRL(sG/sT) : '—'), 'var(--indigo)')
  );

  let leitura;
  if (rOn === null) {{
    leitura = 'Poucos períodos completos para medir a relação' + (view !== 'dia' ? ' (semanas/meses cortados pelo filtro de datas não entram no cálculo)' : '') + '. Use um período maior ou a visão diária.';
  }} else {{
    const atraso = (rLag !== null && rLag >= .3 && rLag > rOn + .1)
      ? ' A relação fica mais forte com atraso de um(a) ' + unid + ' (' + fr(rLag) + '), o que sugere que parte das reservas acontece depois de ver o anúncio.'
      : '';
    const poucos = idx.length < 8 ? ' <b>Atenção:</b> com só ' + idx.length + ' pontos o número é instável; amplie o período (ex.: 90 dias) ou use a visão diária.' : '';
    const fora = nInc ? nInc + ' ' + (view === 'semana' ? 'semana(s) incompleta(s)' : 'mês(es) incompleto(s)') + ' fora do cálculo' : '';
    leitura = 'No período, a correlação entre gasto e bookings online é <b>' + _forcaCorr(rOn) + '</b> (' + fr(rOn) + ', em ' + idx.length + ' pontos' + (fora ? '; ' + fora : '') + ').' + atraso + poucos +
      ' <span style="opacity:.75">Correlação mostra se os dois sobem e descem juntos, mas não prova causa: sazonalidade, feriados e clima também mexem nos bookings. A partir de 0,4 já vale olhar com atenção.</span>';
  }}
  setHtml('inv-leitura', leitura);
}}

// ─── Date range apply ─────────────────────────────────────────────────────────
function applyDateRange(from, to, prev, fulfilTo) {{
  currentFrom = from; currentTo = to;
  // Fulfilments (data do voo) vão até o fim do ciclo 26→25: inclui voos já agendados do ciclo
  const fTo = fulfilTo || (to === HOJE ? fimCiclo(to) : to);

  // ── Período atual ──
  const mDays  = META_DATA.diario.filter(d => d.data >= from && d.data <= to);
  const mGasto = mDays.reduce((s,d)=>s+d.gasto,0);
  const mImpr  = mDays.reduce((s,d)=>s+d.impressoes,0);
  const mClick = mDays.reduce((s,d)=>s+d.cliques,0);
  const mConv  = mDays.reduce((s,d)=>s+(d.conversas||0),0);
  const mConx  = mDays.reduce((s,d)=>s+(d.conexoes||0),0);
  const mCtr   = mImpr  ? mClick/mImpr*100  : 0;
  const mCpc   = mClick ? mGasto/mClick     : 0;
  const mCpm   = mImpr  ? mGasto/mImpr*1000 : 0;

  const rDays  = REZDY_DATA.por_dia.filter(d => d.data >= from && d.data <= to);
  const rConf  = rDays.reduce((s,d)=>s+d.confirmadas,0);
  const rAband = rDays.reduce((s,d)=>s+d.abandonadas,0);
  const rOutras= rDays.reduce((s,d)=>s+(d.outras||0),0);
  const rTotal = rConf + rAband + rOutras;
  const rRec   = rDays.reduce((s,d)=>s+d.receita,0);
  const rTick  = rConf ? rRec/rConf : 0;
  const rTaxa  = rTotal ? rConf/rTotal*100 : 0;
  const mCpa   = rConf ? mGasto/rConf : 0;

  // ── Período de comparação: o informado pela Comparação Personalizada (prev) ou,
  //    no padrão, o mesmo número de dias imediatamente antes ──
  const days = Math.round((new Date(to) - new Date(from)) / 86400000) + 1;
  const prevTo   = new Date(from + 'T12:00:00'); prevTo.setDate(prevTo.getDate()-1);
  const prevFrom = new Date(prevTo);             prevFrom.setDate(prevFrom.getDate()-days+1);
  const pFrom = prev ? prev.from : prevFrom.toISOString().slice(0,10);
  const pTo   = prev ? prev.to   : prevTo.toISOString().slice(0,10);

  const pmDays  = META_DATA.diario.filter(d => d.data >= pFrom && d.data <= pTo);
  const pmGasto = pmDays.reduce((s,d)=>s+d.gasto,0);
  const pmImpr  = pmDays.reduce((s,d)=>s+d.impressoes,0);
  const pmClick = pmDays.reduce((s,d)=>s+d.cliques,0);
  const pmConv  = pmDays.reduce((s,d)=>s+(d.conversas||0),0);
  const pmCtr   = pmImpr  ? pmClick/pmImpr*100  : 0;
  const pmCpc   = pmClick ? pmGasto/pmClick     : 0;
  const pmCpm   = pmImpr  ? pmGasto/pmImpr*1000 : 0;

  const prDays  = REZDY_DATA.por_dia.filter(d => d.data >= pFrom && d.data <= pTo);
  const prConf  = prDays.reduce((s,d)=>s+d.confirmadas,0);
  const prAband = prDays.reduce((s,d)=>s+d.abandonadas,0);
  const prOutras= prDays.reduce((s,d)=>s+(d.outras||0),0);
  const prTotal = prConf + prAband + prOutras;
  const prRec   = prDays.reduce((s,d)=>s+d.receita,0);
  const prTick  = prConf ? prRec/prConf : 0;
  const prCpa   = prConf ? pmGasto/prConf : 0;

  // ── Projeção mensal ──
  const hoje = new Date(HOJE + 'T12:00:00');
  const daysInMonth  = new Date(hoje.getFullYear(), hoje.getMonth()+1, 0).getDate();
  const dayOfMonth   = hoje.getDate();
  const dailyAvgConf = days > 0 ? rConf / days : 0;
  const projMes      = Math.round(dailyAvgConf * daysInMonth);
  const daysLeft     = daysInMonth - dayOfMonth;

  // ── Anomalias simples ──
  // CTR caiu > 30% vs anterior → avisa
  const ctrAnomalia = pmCtr > 0 && mCtr < pmCtr * 0.7;

  // ── Update Visão Geral KPIs ──
  setText('vg-gasto',  fBRL(mGasto));  setHtml('vg-gasto-delta',  fDelta(mGasto, pmGasto, -1));
  setText('vg-impr',   fN(mImpr));     setHtml('vg-impr-delta',   fDelta(mImpr,  pmImpr,   1));
  setText('vg-ctr',    fPct(mCtr));    setHtml('vg-ctr-delta',    fDelta(mCtr,   pmCtr,    1));
  setText('vg-cpc',    fBRL(mCpc));    setHtml('vg-cpc-delta',    fDelta(mCpc,   pmCpc,   -1));
  setText('vg-receita',fBRL(rRec));    setHtml('vg-receita-delta',fDelta(rRec,   prRec,    1));
  setText('vg-conf',   rConf);
  setText('vg-conf-sub', rTotal + ' total (' + fPct(rTaxa) + ' conv.)');
  setText('vg-ticket', fBRL(rTick));   setHtml('vg-ticket-delta', fDelta(rTick,  prTick,   1));
  setText('vg-cpa',    mCpa ? fBRL(mCpa) : '—'); setHtml('vg-cpa-delta', fDelta(mCpa, prCpa, -1));
  // ── Ticket médio por canal (reservas confirmadas, pela data da reserva) ──
  const _tkCanal = (de, ate, canal) => {{
    const l = BOOKINGS.filter(b => b.s === 'CONFIRMED' && b.f === canal && b.d >= de && b.d <= ate);
    return {{ n: l.length, t: l.length ? l.reduce((s, b) => s + b.v, 0) / l.length : 0 }};
  }};
  [['online', 'ONLINE'], ['interno', 'INTERNAL']].forEach(([id, canal]) => {{
    const cur = _tkCanal(from, to, canal), ant = _tkCanal(pFrom, pTo, canal);
    setText('vg-tk-' + id, cur.n ? fBRL(cur.t) : '—');
    setHtml('vg-tk-' + id + '-delta', cur.n && ant.n ? fDelta(cur.t, ant.t, 1) : '');
    setText('vg-tk-' + id + '-sub', cur.n + ' reserva' + (cur.n === 1 ? '' : 's') + (ant.n ? ' · antes: ' + fBRL(ant.t) : ''));
  }});

  renderCanais(from, to, pFrom, pTo);
  renderPagamentos(from, to);

  // ── Update Funil ──
  setText('fn-impr',    fN(mImpr));
  setText('fn-click',   fN(mClick));
  setText('fn-ctr-lbl', fPct(mCtr) + ' CTR' + (ctrAnomalia ? ' ⚠' : ''));
  setText('fn-total',   rTotal);
  setText('fn-conf',    rConf);
  setText('fn-taxa-lbl', fPct(rTaxa) + ' taxa');

  // ── Update Meta Ads KPIs ──
  setText('mk-gasto', fBRL(mGasto)); setHtml('mk-gasto-delta', fDelta(mGasto, pmGasto, -1));
  setText('mk-impr',  fN(mImpr));   setHtml('mk-impr-delta',  fDelta(mImpr,  pmImpr,   1));
  setText('mk-click', fN(mClick));  setHtml('mk-click-delta', fDelta(mClick, pmClick,  1));
  setText('mk-ctr',   fPct(mCtr));  setHtml('mk-ctr-delta',   fDelta(mCtr,   pmCtr,    1) + (ctrAnomalia ? ' <span class="badge badge-anomalia">⚠ anomalia</span>' : ''));
  setText('mk-cpc',   fBRL(mCpc));  setHtml('mk-cpc-delta',   fDelta(mCpc,   pmCpc,   -1));
  setText('mk-cpm',   fBRL(mCpm));  setHtml('mk-cpm-delta',   fDelta(mCpm,   pmCpm,   -1));
  setText('mk-conv',  fN(mConv));   setHtml('mk-conv-delta',  fDelta(mConv,  pmConv,   1));
  setText('mk-conx',  fN(mConx));   setHtml('mk-conx-delta',  fDelta(mConx,  0));

  // ── Update Rezdy KPIs ──
  setText('rk-total',  rTotal);    setHtml('rk-total-delta',  fDelta(rTotal, prTotal,  1));
  setText('rk-conf',   rConf);     setHtml('rk-conf-delta',   fDelta(rConf,  prConf,   1));
  setText('rk-aband',  rAband);    setHtml('rk-aband-delta',  fDelta(rAband, prAband, -1));
  setText('rk-receita',fBRL(rRec));setHtml('rk-receita-delta',fDelta(rRec,   prRec,    1));
  setText('rk-ticket', fBRL(rTick));setHtml('rk-ticket-delta',fDelta(rTick,  prTick,   1));
  setText('rk-taxa',   fPct(rTaxa));setHtml('rk-taxa-delta',  fDelta(rTaxa,  prTotal?prConf/prTotal*100:0, 1));
  setText('rk-proj',   fN(projMes));
  setText('rk-proj-sub', `média ${{dailyAvgConf.toFixed(1)}}/dia · mais ${{daysLeft}} dias restantes`);
  const fulfCiclo = BOOKINGS.filter(b => b.s === 'CONFIRMED' && b.t && b.t >= from && b.t <= fTo);
  const fulfReal  = fulfCiclo.filter(b => b.t < HOJE).length;
  setText('rk-fulfilments', fulfCiclo.length);
  setText('rk-fulfilments-sub', `${{fulfReal}} realizados · ${{fulfCiclo.length - fulfReal}} agendados · até ${{fTo.slice(8,10)}}/${{fTo.slice(5,7)}}`);

  // ── Update charts ──
  _metaDays = mDays;
  buildMetaDiario('chartMetaDiario', mDays);
  buildMetaDiario('chartMetaDiario2', mDays);
  _rezdyDays = rDays;
  const rDaysAgg = aggregateRezdyDays(rDays, _rezdyView);
  buildRezdyDiario('chartRezdyDiario', rDaysAgg);
  buildRezdyStatusDiario('chartRezdyStatusDiario', rDaysAgg);
  buildBookingVsFulfilment('chartBookingVsFulfilment', from, to, fTo);
  buildBookingsFonte(from, to);
  buildInvBookings(from, to);

  // ── Tabelas e gráficos dinâmicos ──
  renderCampanhas(from, to);
  renderProdutos(from, to, pFrom, pTo);
  renderBookings(from, to);
  renderPaises(from, to);
  renderVendedores(from, to);
  renderVendPerf(from, to);
  renderClima(from, to);
  renderHeatmap(from, to);
  renderCupons(from, to);

  // ── Range label + títulos dinâmicos ──
  setText('range-label', days + ' dias selecionados' + (to > HOJE ? ' · vendas até hoje, voos até ' + to.slice(8,10) + '/' + to.slice(5,7) + '/' + to.slice(2,4) : ''));
  const fmtD = d => d.slice(8) + '-' + d.slice(5,7) + '-' + d.slice(0,4);
  setText('camps-title', 'Campanhas — ' + fmtD(from) + ' a ' + fmtD(to));
  renderCriativos(from, to);

  // Avisa a Comparação de Períodos (comparacao.js) sobre o período em uso
  window.__vrPeriodo = {{from, to, pFrom, pTo, custom: !!prev}};
  window.dispatchEvent(new CustomEvent('vr:periodo', {{detail: window.__vrPeriodo}}));
}}

// ─── Navegação do calendário: atalhos, mês e setas ◀ ▶ ───────────────────────
function setRange(from, to) {{
  if (from < D90_FROM) from = D90_FROM;
  if (to > MAX_VOO) to = MAX_VOO;
  if (from > to) return;
  if (window.__vrFp) window.__vrFp.setDate([from, to], false);
  applyDateRange(from, to);
  const sm = document.getElementById('range-mes');
  if (sm) sm.value = (from.slice(8) === '01' && to === ultimoDia(from)) ? from.slice(0,7) : '';
}}

function applyPreset(v) {{
  if (!v) return;
  const fimC = fimCiclo(HOJE), iniC = addDias(addMeses(fimC, -1), 1);   // ciclo atual: 26 → 25
  const mes1 = HOJE.slice(0,8) + '01';
  const r = {{
    '7d':          [addDias(HOJE, -6),  HOJE],
    '30d':         [addDias(HOJE, -29), HOJE],
    '90d':         [addDias(HOJE, -89), HOJE],
    'mes-ant':     [addMeses(mes1, -1), ultimoDia(addMeses(mes1, -1))],
    'ciclo-ant':   [addMeses(iniC, -1), addMeses(fimC, -1)],
    'mes-atual':   [mes1, ultimoDia(mes1)],
    'ciclo-atual': [iniC, fimC],
    'ano-atual':   [HOJE.slice(0,4) + '-01-01', HOJE.slice(0,4) + '-12-31'],
    'prox-30':     [HOJE, addDias(HOJE, 29)],
    'prox-90':     [HOJE, addDias(HOJE, 89)],
    'mes-prox':    [addMeses(mes1, 1), ultimoDia(addMeses(mes1, 1))],
    'ciclo-prox':  [addMeses(iniC, 1), addMeses(fimC, 1)],
    'futuro':      [HOJE, MAX_VOO],
    'tudo':        [D90_FROM, MAX_VOO],
  }}[v];
  if (r) setRange(r[0], r[1]);
}}

function applyMes(ym) {{
  if (!ym) return;
  document.getElementById('range-preset').value = '';
  setRange(ym + '-01', ultimoDia(ym + '-01'));
}}

// Avança/volta o período pelo próprio tamanho: meses inteiros, ciclos 26→25 ou nº de dias
function shiftRange(dir) {{
  const f = currentFrom, t = currentTo;
  const meses = (+t.slice(0,4) - +f.slice(0,4)) * 12 + (+t.slice(5,7) - +f.slice(5,7));
  document.getElementById('range-preset').value = '';
  if (f.slice(8) === '01' && t === ultimoDia(t)) {{
    const n = meses + 1, ini = addMeses(f, dir * n);
    setRange(ini, ultimoDia(addMeses(ini, n - 1)));
  }} else if (f.slice(8) === '26' && t.slice(8) === '25' && meses > 0) {{
    setRange(addMeses(f, dir * meses), addMeses(t, dir * meses));
  }} else {{
    const n = nDiasEntre(f, t);
    setRange(addDias(f, dir * n), addDias(t, dir * n));
  }}
}}

function popularMeses() {{
  const sel = document.getElementById('range-mes');
  if (!sel) return;
  const opts = [];
  for (let ym = D90_FROM.slice(0,7); ym <= MAX_VOO.slice(0,7); ym = addMeses(ym + '-01', 1).slice(0,7)) {{
    const [y, m] = ym.split('-').map(Number);
    opts.push(`<option value="${{ym}}">${{MESES_PT[m-1]}} ${{y}}${{ym > HOJE.slice(0,7) ? ' ✈' : ''}}</option>`);
  }}
  sel.innerHTML = '<option value="">Ir para mês…</option>' + opts.reverse().join('');
}}

// ─── Agenda de voos (pela data do voo) ────────────────────────────────────────
// Reservas confirmadas cujo voo cai no período — inclui datas futuras, para ver como
// está um mês à frente (ex.: fevereiro) e o ritmo de reservas contra o mesmo período
// do ano anterior na mesma antecedência (o que já estava reservado um ano antes de hoje).
let _avView = 'auto', _avFrom = '', _avTo = '';

function setAgendaView(v) {{
  _avView = v;
  ['auto','dia','semana','mes'].forEach(k => {{
    const b = document.getElementById('av-btn-' + k);
    if (b) b.classList.toggle('active', k === v);
  }});
  renderAgendaVoos(_avFrom, _avTo);
}}

function renderAgendaVoos(from, to) {{
  _avFrom = from; _avTo = to;
  const fmtD = d => d.slice(8,10) + '/' + d.slice(5,7) + '/' + d.slice(2,4);
  const varPct = (a, b) => b ? ((a - b) / b * 100) : null;
  const fVar = p => p == null ? '—' : (p >= 0 ? '▲ +' : '▼ ') + p.toFixed(1).replace('.', ',') + '%';
  const voos = BOOKINGS.filter(b => b.t && b.t >= from && b.t <= to);
  const ja   = voos.filter(b => b.t < HOJE);
  const pax  = voos.reduce((s, b) => s + (b.px || 0), 0);
  const rec  = voos.reduce((s, b) => s + (b.v || 0), 0);
  const futuro = to >= HOJE;

  setText('av-sub', `Voos de ${{fmtD(from)}} a ${{fmtD(to)}}` + (futuro ? ` · posição de hoje (${{fmtD(HOJE)}}): o número ainda cresce até a data do voo` : ''));
  setText('av-reservas', fN(voos.length));
  setText('av-reservas-sub', futuro ? `${{ja.length}} já voaram · ${{voos.length - ja.length}} a voar` : 'todos já voaram');
  setText('av-pax', fN(pax));
  setText('av-pax-sub', voos.length ? (pax / voos.length).toFixed(2).replace('.', ',') + ' por reserva' : '');
  setText('av-receita', fBRL(rec));
  setText('av-ticket', voos.length ? fBRL(rec / voos.length) : '—');

  // Mesmo período um ano antes: total final e o que já estava reservado na mesma antecedência
  const lyFrom = addAnos(from, -1), lyTo = addAnos(to, -1), lyHoje = addAnos(HOJE, -1);
  const ly = BOOKINGS.filter(b => b.t && b.t >= lyFrom && b.t <= lyTo);
  const lyMesma = ly.filter(b => b.d <= lyHoje);
  const lyCompleto = lyFrom >= addDias(MIN_RESERVA, 60);   // voos logo após o início dos dados perdem reservas antigas
  const paceEl = document.getElementById('av-pace');
  let p = null;
  if (!ly.length) {{
    setText('av-pace-label', 'vs ano anterior');
    setText('av-pace-sub', 'sem dados do ano anterior');
  }} else if (futuro) {{
    p = varPct(voos.length, lyMesma.length);
    setText('av-pace-label', 'Ritmo vs ano anterior');
    setText('av-pace-sub', `${{fN(lyMesma.length)}} reservadas em ${{fmtD(lyHoje)}} · terminou com ${{fN(ly.length)}}`);
  }} else {{
    p = varPct(voos.length, ly.length);
    setText('av-pace-label', 'vs ano anterior');
    setText('av-pace-sub', `${{fN(ly.length)}} voos em ${{fmtD(lyFrom)}}–${{fmtD(lyTo)}}`);
  }}
  setText('av-pace', fVar(p));
  if (paceEl) paceEl.style.color = p == null ? '' : p >= 0 ? 'var(--green)' : 'var(--red)';

  // Gráfico por data do voo
  const span = nDiasEntre(from, to);
  const view = _avView !== 'auto' ? _avView : span <= 45 ? 'dia' : span <= 200 ? 'semana' : 'mes';
  const bucket = s => {{
    if (view === 'dia') return s;
    if (view === 'mes') return s.slice(0,7);
    const d = new Date(s + 'T12:00:00'); d.setDate(d.getDate() - d.getDay()); return _isoLocal(d);
  }};
  const keys = [];
  for (let s = from; s <= to; s = addDias(s, 1)) {{ const k = bucket(s); if (keys[keys.length-1] !== k) keys.push(k); }}
  const conta = (lista, mapa = s => s) => {{ const m = {{}}; lista.forEach(b => {{ const k = bucket(mapa(b.t)); m[k] = (m[k] || 0) + 1; }}); return m; }};
  const mJa = conta(ja), mAVoar = conta(voos.filter(b => b.t >= HOJE));
  const mLy = conta(ly, s => addAnos(s, 1)), mLyMesma = conta(lyMesma, s => addAnos(s, 1));
  const label = k => view === 'mes' ? MESES_PT[+k.slice(5,7)-1].slice(0,3) + '/' + k.slice(2,4) : fAxis(k);
  const datasets = [
    {{ label:'Já voaram', data:keys.map(k => mJa[k] || 0), backgroundColor:'rgba(6,182,212,.7)', borderRadius:3, stack:'atual', order:3 }},
    {{ label:'Reservados para voar', data:keys.map(k => mAVoar[k] || 0), backgroundColor:'rgba(99,102,241,.75)', borderRadius:3, stack:'atual', order:3 }},
  ];
  if (ly.length) {{
    datasets.push({{ label:'Ano anterior (final)', data:keys.map(k => mLy[k] || 0), type:'line', stack:'ly', borderColor:'#f59e0b',
      backgroundColor:'transparent', tension:0.3, pointRadius:2, borderWidth:2, order:1 }});
    if (futuro) datasets.push({{ label:'Ano anterior na mesma data', data:keys.map(k => mLyMesma[k] || 0), type:'line', stack:'ly2',
      borderColor:'#f59e0b', borderDash:[5,4], backgroundColor:'transparent', tension:0.3, pointRadius:0, borderWidth:1.5, order:2 }});
  }}
  makeChart('chartAgendaVoos', {{
    type: 'bar',
    data: {{ labels: keys.map(label), datasets }},
    options: {{
      responsive:true, interaction:{{mode:'index', intersect:false}},
      plugins:{{ legend:{{ labels:{{ boxWidth:12 }} }} }},
      scales:{{
        x:{{ stacked:true, grid:{{display:false}}, ticks:{{maxTicksLimit:18}} }},
        y:{{ stacked:true, grid:{{color:'rgba(51,65,85,.4)'}}, beginAtZero:true, ticks:{{precision:0}} }}
      }}
    }}
  }});

  setText('av-nota', `Uma reserva conta uma vez, na data do seu voo. Há voos reservados até ${{fmtD(MAX_VOO)}}.`
    + (ly.length ? ' "Ano anterior na mesma data" = o que já estava reservado um ano antes de hoje, para o mesmo período.' : '')
    + (ly.length && !lyCompleto ? ' ⚠ O ano anterior pode estar incompleto: reservas feitas antes de ' + fmtD(MIN_RESERVA) + ' não estão nos dados.' : ''));
}}

// ─── Render dinâmico de campanhas, produtos e bookings ───────────────────────

function renderCampanhas(from, to) {{
  const agg = {{}};
  for (const camp of CAMPS_DIARIO) {{
    agg[camp.id] = {{nome: camp.nome, g:0, i:0, c:0, m:0, a:0}};
    for (const [data, d] of Object.entries(camp.daily)) {{
      if (data >= from && data <= to) {{
        agg[camp.id].g += d.g; agg[camp.id].i += d.i;
        agg[camp.id].c += d.c; agg[camp.id].m += d.m; agg[camp.id].a += d.a;
      }}
    }}
  }}
  const camps = Object.values(agg).filter(c=>c.g>0).sort((a,b)=>b.g-a.g);
  const tbody = document.getElementById('camps-body');
  if (!tbody) return;
  tbody.innerHTML = camps.map(c => {{
    const tipo = c.nome.includes('[MSG]')?'MSG':c.nome.includes('[CONV]')?'CONV':'TRAF';
    const tc   = tipo==='CONV'?'#6366f1':tipo==='MSG'?'#22c55e':'#06b6d4';
    const ctr  = c.i ? c.c/c.i*100 : 0;
    const cpc  = c.c ? c.g/c.c     : 0;
    const cm   = c.m ? c.g/c.m     : 0;
    const ca   = c.a ? c.g/c.a     : 0;
    const nomeEsc = escHtml(c.nome.slice(0,55));
    return `<tr>
      <td title="${{escHtml(c.nome)}}"><span style="font-size:.65rem;font-weight:700;padding:1px 6px;border-radius:4px;background:${{tc}}22;color:${{tc}};margin-right:6px">${{tipo}}</span><span style="font-weight:500">${{nomeEsc}}</span></td>
      <td style="text-align:right;color:#6366f1;font-weight:600">${{fBRL(c.g)}}</td>
      <td style="text-align:right">${{fN(c.i)}}</td>
      <td style="text-align:right">${{fN(c.c)}}</td>
      <td style="text-align:right;color:#06b6d4">${{ctr.toFixed(2)}}%</td>
      <td style="text-align:right">${{fBRL(cpc)}}</td>
      <td style="text-align:right;color:#22c55e;font-weight:600">${{fN(c.m)}}</td>
      <td style="text-align:right;color:#94a3b8">${{cm ? fBRL(cm) : '—'}}</td>
      <td style="text-align:right;color:#6366f1;font-weight:600">${{fN(c.a)}}</td>
      <td style="text-align:right;color:#94a3b8">${{ca ? fBRL(ca) : '—'}}</td>
    </tr>`;
  }}).join('');

  // Gráfico gasto por campanha
  const top7 = camps.slice(0,7);
  makeChart('chartCampanhas',{{
    type:'bar',
    data:{{labels:top7.map(c=>c.nome.slice(0,35)),datasets:[{{label:'Gasto (R$)',data:top7.map(c=>c.g),backgroundColor:'rgba(99,102,241,.75)',borderRadius:4}}]}},
    options:{{indexAxis:'y',responsive:true,plugins:{{legend:{{display:false}},tooltip:{{callbacks:{{label:ctx=>fBRL(ctx.raw)}}}}}},scales:{{x:{{grid:{{color:'rgba(51,65,85,.4)'}},ticks:{{callback:v=>'R$'+v.toLocaleString('pt-BR')}}}},y:{{grid:{{display:false}}}}}}}}
  }});
}}

function renderProdutos(from, to, pFrom, pTo) {{
  // Reservas confirmadas por produto, pela data da reserva: período atual × período anterior
  const agrupar = (ini, fim) => {{
    const r = {{}};
    if (!ini || !fim) return r;
    for (const b of BOOKINGS) {{
      if (b.d < ini || b.d > fim || b.s !== 'CONFIRMED') continue;
      const p = r[b.p] ||= {{conf:0, rec:0}};
      p.conf++; p.rec += b.v;
    }}
    return r;
  }};
  const prods = agrupar(from, to), ant = agrupar(pFrom, pTo);
  const vazio = {{conf:0, rec:0}};
  const nomes = [...new Set([...Object.keys(prods), ...Object.keys(ant)])]
    .sort((a, b) => (prods[b]||vazio).rec - (prods[a]||vazio).rec || (ant[b]||vazio).rec - (ant[a]||vazio).rec);
  const fdm = s => s ? s.slice(8,10) + '/' + s.slice(5,7) + '/' + s.slice(2,4) : '';
  setText('prod-periodos', pFrom ? `· ${{fdm(from)}}–${{fdm(to)}} vs ${{fdm(pFrom)}}–${{fdm(pTo)}} (confirmadas, pela data da reserva)` : '');
  const tk = p => p.conf ? p.rec / p.conf : 0;
  const varTd = (cur, prev) => `<td style="text-align:right;font-size:.75rem;white-space:nowrap">${{prev ? fDelta(cur, prev).replace(' vs ant.', '') : (cur ? '<span style="color:var(--sub)">novo</span>' : '—')}}</td>`;
  const sub = 'text-align:right;color:var(--sub)';
  const linha = (nome, p, a, negrito) => `<tr${{negrito ? ' style="font-weight:700;border-top:2px solid var(--border)"' : ''}}><td style="font-weight:${{negrito ? 700 : 500}}">${{nome}}</td>`
    + `<td style="text-align:right"><span class="badge badge-green">${{p.conf}}</span></td><td style="${{sub}}">${{a.conf}}</td>${{varTd(p.conf, a.conf)}}`
    + `<td style="text-align:right;color:#22c55e">${{fBRL(p.rec)}}</td><td style="${{sub}}">${{fBRL(a.rec)}}</td>${{varTd(p.rec, a.rec)}}`
    + `<td style="text-align:right">${{p.conf ? fBRL(tk(p)) : '—'}}</td>${{p.conf ? varTd(tk(p), tk(a)) : '<td style="text-align:right">—</td>'}}</tr>`;
  const soma = o => Object.values(o).reduce((s, p) => ({{conf: s.conf + p.conf, rec: s.rec + p.rec}}), {{conf:0, rec:0}});
  const tbody = document.getElementById('prod-body');
  if (tbody) tbody.innerHTML = nomes.length
    ? nomes.map(n => linha(n, prods[n]||vazio, ant[n]||vazio)).join('') + linha('Total', soma(prods), soma(ant), true)
    : '<tr><td colspan="9" style="color:var(--sub)">Nenhuma reserva confirmada no período.</td></tr>';
  const lista = Object.entries(prods).sort((a,b)=>b[1].rec-a[1].rec);

  // Gráfico donut de produtos
  const top8 = lista.slice(0,8);
  makeChart('chartProdutos',{{
    type:'doughnut',
    data:{{labels:top8.map(([n])=>n.slice(0,30)),datasets:[{{data:top8.map(([,p])=>p.rec),backgroundColor:['#6366f1','#22c55e','#06b6d4','#f59e0b','#ec4899','#8b5cf6','#14b8a6','#f97316'],borderWidth:0,hoverOffset:6}}]}},
    options:{{responsive:true,plugins:{{legend:{{position:'right',labels:{{boxWidth:12,padding:12}}}},tooltip:{{callbacks:{{label:ctx=>ctx.label+': '+fBRL(ctx.raw)}}}}}}}}
  }});
}}

const _criativosCollapsed = {{MSG:false, CONV:false, TRAF:false}};

function toggleCriativosTipo(tipo) {{
  _criativosCollapsed[tipo] = !_criativosCollapsed[tipo];
  const rows  = document.querySelectorAll(`[data-criativos="${{tipo}}"]`);
  const icon  = document.getElementById(`criativos-icon-${{tipo}}`);
  const label = document.getElementById(`criativos-label-${{tipo}}`);
  const hidden = _criativosCollapsed[tipo];
  rows.forEach(r => r.style.display = hidden ? 'none' : '');
  if (icon)  icon.textContent  = hidden ? '▼' : '▲';
  if (label) label.textContent = hidden ? 'Expandir' : 'Minimizar';
}}

function renderCriativos(from, to) {{
  const TIPO_COLOR = {{MSG:'#22c55e', CONV:'#6366f1', TRAF:'#06b6d4'}};
  const TIPO_LABEL = {{MSG:'Mensagens', CONV:'Conversão / Carrinho', TRAF:'Tráfego'}};

  // Seleciona o período mais próximo ao range selecionado
  const days = from && to ? Math.round((new Date(to) - new Date(from)) / 86400000) + 1 : 30;
  let periodoKey = 'd90';
  let periodoLabel = 'últ. 90 dias';
  if (days <= 7)  {{ periodoKey = 'd7';  periodoLabel = 'últ. 7 dias';  }}
  else if (days <= 14) {{ periodoKey = 'd14'; periodoLabel = 'últ. 14 dias'; }}
  else if (days <= 30) {{ periodoKey = 'd30'; periodoLabel = 'últ. 30 dias'; }}
  const data = (CRIATIVOS_PERIODOS[periodoKey] || CRIATIVOS_PERIODOS.d30 || []);
  setText('criativos-title', '🎨 Criativos — ' + periodoLabel);

  const grupos = {{MSG:[], CONV:[], TRAF:[]}};
  for (const a of data) {{
    const t = a.camp.includes('[MSG]') ? 'MSG' : a.camp.includes('[CONV]') ? 'CONV' : 'TRAF';
    grupos[t].push({{...a, tipo:t}});
  }}

  let html = '';
  for (const tipo of ['MSG','CONV','TRAF']) {{
    const ads = grupos[tipo];
    if (!ads.length) continue;
    const tc      = TIPO_COLOR[tipo];
    const hidden  = _criativosCollapsed[tipo];
    html += `<tr style="background:rgba(99,102,241,.07);cursor:pointer" onclick="toggleCriativosTipo('${{tipo}}')">
      <td colspan="7" style="padding:10px 12px">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <span style="font-weight:700;font-size:.72rem;color:${{tc}};letter-spacing:.06em;text-transform:uppercase">
            ${{TIPO_LABEL[tipo]}} &nbsp;·&nbsp; ${{ads.length}} criativos
          </span>
          <span style="font-size:.7rem;color:#94a3b8;display:flex;align-items:center;gap:4px;user-select:none">
            <span id="criativos-icon-${{tipo}}">${{hidden ? '▼' : '▲'}}</span>
            <span id="criativos-label-${{tipo}}">${{hidden ? 'Expandir' : 'Minimizar'}}</span>
          </span>
        </div>
      </td>
    </tr>`;
    for (const a of ads) {{
      const isMsg      = tipo === 'MSG';
      const resultado  = isMsg ? a.msg : a.cart;
      const custo_res  = resultado ? fBRL(a.gasto / resultado) : '—';
      const res_label  = resultado ? `${{resultado}} ${{isMsg ? 'msg' : 'cart'}}` : '—';
      const nomeEsc    = escHtml(a.nome);
      html += `<tr data-criativos="${{tipo}}" style="${{hidden ? 'display:none' : ''}}">
        <td style="font-family:monospace;font-size:.7rem;color:#94a3b8;white-space:nowrap">${{escHtml(a.id)}}</td>
        <td style="font-size:.82rem;max-width:260px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{nomeEsc}}">${{nomeEsc.slice(0,55)}}</td>
        <td style="text-align:right">${{fN(a.impr)}}</td>
        <td style="text-align:right;color:#06b6d4">${{a.ctr.toFixed(2)}}%</td>
        <td style="text-align:right">${{fBRL(a.cpc)}}</td>
        <td style="text-align:right;color:#22c55e;font-weight:600">${{custo_res}}</td>
        <td style="text-align:right;color:#94a3b8;font-size:.78rem">${{res_label}}</td>
      </tr>`;
    }}
  }}
  const el = document.getElementById('criativos-body');
  if (el) el.innerHTML = html;
  renderLinks(data, periodoLabel);
}}

// ─── Investimento por link de destino (mesmo período dos criativos) ─────────
function rotuloLink(url) {{
  if (!url) return 'Sem link (ação no app)';
  const u = url.toLowerCase();
  const min = u.match(/([0-9]+)[-_ ]?min/);
  if (min && u.includes('verticalrio')) return 'Voo ' + min[1] + ' min';
  if (u.includes('instagram.com')) return 'Perfil do Instagram';
  if (u.includes('whatsapp') || u.includes('wa.me')) return 'WhatsApp';
  if (u.includes('verticalrio')) return 'Site — outras páginas';
  return 'Outros sites';
}}

function renderLinks(data, periodoLabel) {{
  setText('links-title', '🔗 Investimento por link de destino — ' + periodoLabel);
  const grupos = {{}};
  let total = 0;
  for (const a of data) {{
    const link = a.link ? a.link.split('?')[0].replace(/[/]$/, '') : '';
    const rotulo = rotuloLink(link);
    // Voos somam todas as versões do link (idiomas, UTMs); o resto fica separado por URL
    const g = grupos[rotulo.startsWith('Voo') ? rotulo : link] ||= {{links: new Set(), rotulo, ads: 0, gasto: 0, impr: 0, click: 0}};
    if (link) g.links.add(link);
    g.ads++; g.gasto += a.gasto; g.impr += a.impr; g.click += a.click;
    total += a.gasto;
  }}
  const linhas = Object.values(grupos).sort((x, y) => y.gasto - x.gasto);
  const el = document.getElementById('links-body');
  if (!el) return;
  if (!data.some(a => 'link' in a)) {{
    el.innerHTML = '<tr><td colspan="9" style="color:#94a3b8;font-size:.8rem">Links ainda não coletados — aparecem na próxima atualização dos dados.</td></tr>';
    return;
  }}
  const td = (v, s = '') => `<td style="text-align:right;${{s}}">${{v}}</td>`;
  el.innerHTML = linhas.map(g => `<tr>
      <td style="font-weight:600;white-space:nowrap">${{escHtml(g.rotulo)}}</td>
      <td style="font-size:.75rem;max-width:280px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{escHtml([...g.links].join(' · '))}}">${{[...g.links].map(l => `<a href="${{escHtml(l)}}" target="_blank" rel="noopener" style="color:#06b6d4">${{escHtml(l.replace(/^https?:[/][/](www[.])?/, ''))}}</a>`).join('<br>') || '—'}}</td>
      ${{td(g.ads)}}${{td(fBRL(g.gasto), 'font-weight:600')}}${{td(total ? (g.gasto / total * 100).toFixed(1) + '%' : '—', 'color:#94a3b8')}}
      ${{td(fN(g.impr))}}${{td(fN(g.click))}}${{td(g.impr ? (g.click / g.impr * 100).toFixed(2) + '%' : '—', 'color:#06b6d4')}}${{td(g.click ? fBRL(g.gasto / g.click) : '—')}}
    </tr>`).join('') + `<tr style="border-top:1px solid rgba(148,163,184,.3)">
      <td style="font-weight:700">Total</td><td></td>${{td(data.length, 'font-weight:700')}}${{td(fBRL(total), 'font-weight:700')}}${{td('100%', 'color:#94a3b8')}}<td colspan="4"></td></tr>`;
}}

// ─── Cupons — multi-select e comparação ──────────────────────────────────────
const CUPOM_COLORS = ['#6366f1','#22c55e','#f59e0b','#ef4444','#06b6d4','#a855f7','#f97316','#14b8a6'];
let selectedCupons = new Set();

function toggleCupom(c) {{
  if (selectedCupons.has(c)) selectedCupons.delete(c);
  else selectedCupons.add(c);
  renderCupons(currentFrom, currentTo);
}}

function clearCupomSel() {{
  selectedCupons.clear();
  renderCupons(currentFrom, currentTo);
}}

function _buildPills(cupons) {{
  const allPillsEl  = document.getElementById('cupom-all-pills');
  const selPillsEl  = document.getElementById('cupom-pills');
  const clearBtn    = document.getElementById('cupom-clear-btn');
  if (!allPillsEl) return;

  // Chips clicáveis de todos os cupons do período
  allPillsEl.innerHTML = cupons.map((c, i) => {{
    const sel  = selectedCupons.has(c);
    const col  = CUPOM_COLORS[i % CUPOM_COLORS.length];
    const bg   = sel ? col : 'transparent';
    const border = sel ? col : 'var(--border)';
    const color  = sel ? '#fff' : 'var(--sub)';
    return `<button onclick="toggleCupom('${{c}}')"
      style="background:${{bg}};border:1.5px solid ${{border}};color:${{color}};border-radius:99px;
             padding:3px 12px;font-size:.73rem;font-weight:600;cursor:pointer;transition:all .15s"
      title="${{sel ? 'Remover' : 'Adicionar'}} da comparação">${{c}}</button>`;
  }}).join('');

  // Pills selecionados no topo
  if (selectedCupons.size > 0) {{
    selPillsEl.innerHTML = [...selectedCupons].map((c,i) => {{
      const col = CUPOM_COLORS[cupons.indexOf(c) % CUPOM_COLORS.length];
      return `<span style="background:${{col}};color:#fff;border-radius:99px;padding:2px 10px;font-size:.72rem;font-weight:700">${{c}}</span>`;
    }}).join('');
    if (clearBtn) clearBtn.style.display = 'inline-block';
  }} else {{
    selPillsEl.innerHTML = '';
    if (clearBtn) clearBtn.style.display = 'none';
  }}
}}

function _renderComparacao(cupons, allInPeriod, fonteFilter) {{
  const panel = document.getElementById('cupom-comparar');
  if (!panel) return;
  if (cupons.length < 2) {{ panel.style.display = 'none'; return; }}
  panel.style.display = 'block';

  // Agrega métricas por cupom
  const stats = {{}};
  for (const c of cupons) stats[c] = {{usos:0,receita:0,pax:0,tickets:[]}};
  for (const b of allInPeriod) {{
    if (!cupons.includes(b.coupon)) continue;
    if (fonteFilter && (b.fonte||'ONLINE').toUpperCase() !== fonteFilter) continue;
    stats[b.coupon].usos    += 1;
    stats[b.coupon].receita += b.valor;
    stats[b.coupon].pax     += (b.pax || 1);
    stats[b.coupon].tickets.push(b.valor);
  }}

  // Tabela comparativa
  const headEl = document.getElementById('cupom-comparar-head');
  const bodyEl = document.getElementById('cupom-comparar-body');
  if (headEl) {{
    headEl.innerHTML = '<th>Métrica</th>' +
      cupons.map((c,i) => `<th style="text-align:right;color:${{CUPOM_COLORS[i%CUPOM_COLORS.length]}}">${{c}}</th>`).join('');
  }}
  const rows = [
    ['Voos Confirmados', c => fN(stats[c].usos)],
    ['Receita Total',    c => fBRL(stats[c].receita)],
    ['Ticket Médio',     c => stats[c].usos ? fBRL(stats[c].receita/stats[c].usos) : '—'],
    ['PAX Total',        c => fN(stats[c].pax)],
  ];
  if (bodyEl) {{
    bodyEl.innerHTML = rows.map(([label, fn]) => {{
      const vals = cupons.map(c => ({{c, v: stats[c].usos ? stats[c].receita/stats[c].usos : 0, raw: fn(c)}}));
      return `<tr><td style="color:#94a3b8;font-size:.8rem">${{label}}</td>` +
        cupons.map((c,i) => `<td style="text-align:right;font-weight:600;color:${{CUPOM_COLORS[i%CUPOM_COLORS.length]}}">${{fn(c)}}</td>`).join('') +
        '</tr>';
    }}).join('');
  }}

  // Gráfico de barras
  const datasets = [
    {{ label:'Voos', data: cupons.map(c => stats[c].usos), backgroundColor: cupons.map((_,i) => CUPOM_COLORS[i%CUPOM_COLORS.length]+'cc') }},
  ];
  makeChart('chartCupomComparacao', {{
    type: 'bar',
    data: {{ labels: cupons, datasets }},
    options: {{
      responsive:true, maintainAspectRatio:true,
      plugins:{{ legend:{{display:false}}, tooltip:{{callbacks:{{
        afterLabel: (ctx) => 'Receita: ' + fBRL(stats[cupons[ctx.dataIndex]].receita)
      }}}} }},
      scales:{{ y:{{ beginAtZero:true, ticks:{{stepSize:1}} }} }},
    }}
  }});
}}

function renderCupons(from, to) {{
  const fonteFilter  = (document.getElementById('cupom-detail-filter-fonte')  || {{}}).value || '';
  const allInPeriod  = VOOS_CUPOM.filter(b => b.data >= from && b.data <= to);
  const allCupons    = [...new Set(allInPeriod.map(b => b.coupon))].sort();

  // Remove cupons que sumiram do período
  for (const c of selectedCupons) {{ if (!allCupons.includes(c)) selectedCupons.delete(c); }}

  _buildPills(allCupons);

  const activeSel = [...selectedCupons];
  const filtered = allInPeriod.filter(b =>
    (!fonteFilter || (b.fonte||'ONLINE').toUpperCase() === fonteFilter) &&
    (activeSel.length === 0 || activeSel.includes(b.coupon))
  );

  // Agrega por cupom (confirmados)
  const agr = {{}};
  for (const b of filtered) {{
    if (!agr[b.coupon]) agr[b.coupon] = {{ usos:0, receita:0, produtos:{{}} }};
    agr[b.coupon].usos    += 1;
    agr[b.coupon].receita += b.valor;
    agr[b.coupon].produtos[b.produto] = (agr[b.coupon].produtos[b.produto] || 0) + 1;
  }}

  const resumoList = Object.entries(agr)
    .map(([cupom, d]) => ({{
      cupom,
      usos:     d.usos,
      receita:  d.receita,
      ticket:   d.usos ? d.receita / d.usos : 0,
      produto_top: Object.entries(d.produtos).sort((a,b)=>b[1]-a[1])[0]?.[0] || '—',
    }}))
    .sort((a, b) => b.usos - a.usos);

  // Atualiza badge
  const badge = document.getElementById('cupom-count');
  if (badge) badge.textContent = filtered.length + ' voos · ' + resumoList.length + ' cupons';

  // Mostra/oculta seções
  const vazio   = document.getElementById('cupom-vazio');
  const tabelas = document.getElementById('cupom-tabelas');
  if (filtered.length === 0) {{
    if (vazio)   vazio.style.display   = 'block';
    if (tabelas) tabelas.style.display = 'none';
    return;
  }}
  if (vazio)   vazio.style.display   = 'none';
  if (tabelas) tabelas.style.display = 'block';

  // ── Painel de comparação (ativa com 2+ cupons selecionados) ──────────────
  _renderComparacao([...selectedCupons], allInPeriod, fonteFilter);

  // ── Status por cupom (todos os status, período filtrado por data de criação) ──
  const statusBody = document.getElementById('cupom-status-body');
  if (statusBody) {{
    statusBody.innerHTML = CUPOM_STATUS
      .filter(cs => {{
        // inclui apenas cupons que têm ao menos 1 booking no período (via confirmados filtrados)
        const cuponsNoPeriodo = new Set(filtered.map(b => b.coupon));
        return cuponsNoPeriodo.has(cs.cupom) || cs.conf > 0 || cs.aband > 0 || cs.canc > 0;
      }})
      .filter(cs => new Set(filtered.map(b => b.coupon)).has(cs.cupom))
      .map(cs => {{
        const taxa = cs.total ? Math.round(cs.conf / cs.total * 100) : 0;
        const taxaColor = taxa >= 60 ? '#22c55e' : taxa >= 40 ? '#f59e0b' : '#ef4444';
        return `<tr>
          <td><span class="badge badge-blue" style="font-size:.82rem;padding:3px 10px">${{cs.cupom}}</span></td>
          <td style="text-align:right;font-weight:700;color:#22c55e">${{cs.conf}}</td>
          <td style="text-align:right;color:#ef4444">${{cs.aband}}</td>
          <td style="text-align:right;color:#94a3b8">${{cs.canc}}</td>
          <td style="text-align:right;font-weight:600">${{cs.total}}</td>
          <td style="text-align:right;font-weight:700;color:${{taxaColor}}">${{taxa}}%</td>
        </tr>`;
      }}).join('');
  }}

  // Resumo por cupom (confirmados)
  const resumoBody = document.getElementById('cupom-resumo-body');
  if (resumoBody) {{
    resumoBody.innerHTML = resumoList.map(cr => `
      <tr>
        <td><span class="badge badge-blue" style="font-size:.82rem;padding:3px 10px">${{cr.cupom}}</span></td>
        <td style="text-align:right;font-weight:700;color:#22c55e">${{cr.usos}}</td>
        <td style="text-align:right;color:#22c55e;font-weight:600">${{fBRL(cr.receita)}}</td>
        <td style="text-align:right">${{fBRL(cr.ticket)}}</td>
        <td style="color:#94a3b8;font-size:.8rem">${{cr.produto_top.slice(0,45)}}</td>
      </tr>`).join('');
  }}

  // Detalhe por voo
  const detailBody = document.getElementById('cupom-detail-body');
  if (detailBody) {{
    detailBody.innerHTML = filtered.map(b => `
      <tr>
        <td style="font-family:monospace;font-size:.78rem">${{escHtml(b.numero)}}</td>
        <td><span class="badge badge-blue">${{escHtml(b.coupon)}}</span></td>
        <td style="font-weight:500;max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{escHtml(b.produto)}}">${{escHtml(b.produto)}}</td>
        <td style="text-align:right">${{b.pax || '—'}}</td>
        <td style="text-align:right;color:#22c55e;font-weight:600">${{fBRL(b.valor)}}</td>
        <td style="color:#94a3b8">${{fDate(b.data)}}</td>
        <td style="color:#94a3b8">${{b.tour_dt ? fDate(b.tour_dt) : '—'}}</td>
        <td style="font-size:.75rem;color:#94a3b8">${{escHtml(b.fonte || 'ONLINE')}}</td>
        <td style="color:#94a3b8;font-size:.8rem;max-width:130px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{escHtml(b.nome)}}">${{escHtml(b.nome)}}</td>
      </tr>`).join('');
  }}
}}

let _lastBookingsFiltered = [];

function renderBookings(from, to) {{
  const tbody = document.getElementById('book-body');
  if (!tbody) return;
  const statusFilter   = (document.getElementById('book-filter-status') || {{}}).value || '';
  const vendedorFilter = (document.getElementById('book-filter-vendedor') || {{}}).value || '';
  const searchVal    = ((document.getElementById('book-search') || {{}}).value || '').toLowerCase().trim();
  // Filtrando por um vendedor específico: inclui também as reservas dele
  // CANCELLED/ON_HOLD (fora do BOOKINGS principal, que é só CONFIRMED).
  const pool = vendedorFilter
    ? BOOKINGS.concat(BOOKINGS_VEND_EXTRA).sort((a,b) => b.d.localeCompare(a.d))
    : BOOKINGS;
  const filtered = pool.filter(b => {{
    if (b.d < from || b.d > to) return false;
    if (vendedorFilter) {{
      if (b.vend !== vendedorFilter) return false;
    }} else if (statusFilter && b.s !== statusFilter) return false;
    if (searchVal) {{
      const haystack = (b.n + ' ' + b.p + ' ' + (b.f||'') + ' ' + (b.com||'')).toLowerCase();
      if (!haystack.includes(searchVal)) return false;
    }}
    return true;
  }});
  _lastBookingsFiltered = filtered;
  setText('book-count', filtered.length + ' resultados');
  const rows = filtered.slice(0, 300);
  tbody.innerHTML = rows.map(b => {{
    const sc   = b.s==='CONFIRMED'?'badge-green':(b.s==='ABANDONED_CART'||b.s==='CANCELLED')?'badge-red':'badge-amber';
    const flag = countryFlag(b.cc);
    const pEsc = escHtml(b.p);
    return `<tr>
      <td style="font-family:monospace;font-size:.78rem">${{escHtml(b.n)}}</td>
      <td><span class="badge ${{sc}}">${{b.s.replace(/_/g,' ')}}</span></td>
      <td style="max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{pEsc}}">${{pEsc}}</td>
      <td style="text-align:right;color:#94a3b8">${{b.px||1}}</td>
      <td style="text-align:right;font-weight:500">${{fBRL(b.v)}}</td>
      <td style="color:#94a3b8">${{fDate(b.d)}}</td>
      <td style="color:#06b6d4">${{b.t ? fDate(b.t) : '—'}}</td>
      <td style="font-size:.75rem;color:#94a3b8">${{escHtml(b.f||'ONLINE')}}</td>
      <td style="font-size:.8rem" title="${{escHtml(b.cc||'')}}">${{flag}} ${{countryName(b.cc)}}</td>
      <td style="color:#94a3b8;font-size:.8rem;max-width:130px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{escHtml(b.f==='INTERNAL'?(b.nome||'-'):'')}}">${{b.f==='INTERNAL' ? escHtml(b.nome||'-') : '—'}}</td>
      <td style="font-size:.8rem;color:#94a3b8">${{b.vend ? escHtml(b.vend) : '—'}}</td>
      <td style="color:#94a3b8;font-size:.8rem;max-width:220px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${{escHtml(b.com||'')}}">${{b.com ? escHtml(b.com) : '—'}}</td>
    </tr>`;
  }}).join('');
  if (filtered.length > 300) {{
    tbody.innerHTML += `<tr><td colspan="12" style="text-align:center;color:#94a3b8;padding:12px">… e mais ${{filtered.length-300}} reservas. Use a busca ou filtre por status.</td></tr>`;
  }}
}}

function exportCSV() {{
  const rows = _lastBookingsFiltered.length ? _lastBookingsFiltered
    : BOOKINGS.filter(b => b.d >= currentFrom && b.d <= currentTo);
  const header = ['Nº Pedido','Status','Produto','PAX','Valor','Reservado em','Voo em','Fonte','País','Cliente (interno)','Vendedor','Comentários'];
  const lines = [header.join(';')];
  for (const b of rows) {{
    lines.push([
      b.n, b.s, '"'+String(b.p||'').replace(/"/g,'""')+'"',
      b.px||1, String(b.v).replace('.',','),
      fDate(b.d), b.t ? fDate(b.t) : '',
      b.f||'ONLINE', b.cc||'',
      b.f==='INTERNAL' ? '"'+String(b.nome||'').replace(/"/g,'""')+'"' : '',
      '"'+String(b.vend||'').replace(/"/g,'""')+'"',
      '"'+String(b.com||'').replace(/"/g,'""')+'"'
    ].join(';'));
  }}
  const blob = new Blob(['﻿'+lines.join('\\n')], {{type:'text/csv;charset=utf-8'}});
  const url  = URL.createObjectURL(blob);
  const a    = document.createElement('a');
  a.href = url; a.download = 'bookings_'+currentFrom+'_'+currentTo+'.csv';
  a.click(); URL.revokeObjectURL(url);
}}

function countryFlag(cc) {{
  if (!cc || cc.length !== 2) return '';
  return cc.toUpperCase().replace(/./g, c =>
    String.fromCodePoint(0x1F1E6 - 65 + c.charCodeAt(0)));
}}

const COUNTRY_NAMES = {{
  'AF':'Afeganistão','AL':'Albânia','DZ':'Argélia','AD':'Andorra','AO':'Angola',
  'AG':'Antígua e Barbuda','AR':'Argentina','AM':'Armênia','AU':'Austrália',
  'AT':'Áustria','AZ':'Azerbaijão','BS':'Bahamas','BH':'Bahrein','BD':'Bangladesh',
  'BB':'Barbados','BY':'Bielorrússia','BE':'Bélgica','BZ':'Belize','BJ':'Benin',
  'BT':'Butão','BO':'Bolívia','BA':'Bósnia e Herzegovina','BW':'Botsuana',
  'BR':'Brasil','BN':'Brunei','BG':'Bulgária','BF':'Burkina Faso','BI':'Burundi',
  'CV':'Cabo Verde','KH':'Camboja','CM':'Camarões','CA':'Canadá','CF':'Rep. Centro-Africana',
  'TD':'Chade','CL':'Chile','CN':'China','CO':'Colômbia','KM':'Comores',
  'CG':'Congo','CD':'Congo (RDC)','CR':'Costa Rica','HR':'Croácia','CU':'Cuba',
  'CY':'Chipre','CZ':'República Tcheca','DK':'Dinamarca','DJ':'Djibuti',
  'DM':'Dominica','DO':'República Dominicana','EC':'Equador','EG':'Egito',
  'SV':'El Salvador','GQ':'Guiné Equatorial','ER':'Eritreia','EE':'Estônia',
  'SZ':'Eswatini','ET':'Etiópia','FJ':'Fiji','FI':'Finlândia','FR':'França',
  'GA':'Gabão','GM':'Gâmbia','GE':'Geórgia','DE':'Alemanha','GH':'Gana',
  'GR':'Grécia','GD':'Granada','GT':'Guatemala','GN':'Guiné','GW':'Guiné-Bissau',
  'GY':'Guiana','HT':'Haiti','HN':'Honduras','HU':'Hungria','IS':'Islândia',
  'IN':'Índia','ID':'Indonésia','IR':'Irã','IQ':'Iraque','IE':'Irlanda',
  'IL':'Israel','IT':'Itália','JM':'Jamaica','JP':'Japão','JO':'Jordânia',
  'KZ':'Cazaquistão','KE':'Quênia','KI':'Kiribati','KP':'Coreia do Norte',
  'KR':'Coreia do Sul','KW':'Kuwait','KG':'Quirguistão','LA':'Laos','LV':'Letônia',
  'LB':'Líbano','LS':'Lesoto','LR':'Libéria','LY':'Líbia','LI':'Liechtenstein',
  'LT':'Lituânia','LU':'Luxemburgo','MG':'Madagascar','MW':'Malawi','MY':'Malásia',
  'MV':'Maldivas','ML':'Mali','MT':'Malta','MH':'Ilhas Marshall','MR':'Mauritânia',
  'MU':'Maurício','MX':'México','FM':'Micronésia','MD':'Moldávia','MC':'Mônaco',
  'MN':'Mongólia','ME':'Montenegro','MA':'Marrocos','MZ':'Moçambique','MM':'Myanmar',
  'NA':'Namíbia','NR':'Nauru','NP':'Nepal','NL':'Países Baixos','NZ':'Nova Zelândia',
  'NI':'Nicarágua','NE':'Níger','NG':'Nigéria','MK':'Macedônia do Norte','NO':'Noruega',
  'OM':'Omã','PK':'Paquistão','PW':'Palau','PA':'Panamá','PG':'Papua Nova Guiné',
  'PY':'Paraguai','PE':'Peru','PH':'Filipinas','PL':'Polônia','PT':'Portugal',
  'QA':'Catar','RO':'Romênia','RU':'Rússia','RW':'Ruanda','KN':'São Cristóvão e Nevis',
  'LC':'Santa Lúcia','VC':'São Vicente e Granadinas','WS':'Samoa','SM':'San Marino',
  'ST':'São Tomé e Príncipe','SA':'Arábia Saudita','SN':'Senegal','RS':'Sérvia',
  'SC':'Seicheles','SL':'Serra Leoa','SG':'Singapura','SK':'Eslováquia','SI':'Eslovênia',
  'SB':'Ilhas Salomão','SO':'Somália','ZA':'África do Sul','SS':'Sudão do Sul',
  'ES':'Espanha','LK':'Sri Lanka','SD':'Sudão','SR':'Suriname','SE':'Suécia',
  'CH':'Suíça','SY':'Síria','TW':'Taiwan','TJ':'Tajiquistão','TZ':'Tanzânia',
  'TH':'Tailândia','TL':'Timor-Leste','TG':'Togo','TO':'Tonga','TT':'Trinidad e Tobago',
  'TN':'Tunísia','TR':'Turquia','TM':'Turcomenistão','TV':'Tuvalu','UG':'Uganda',
  'UA':'Ucrânia','AE':'Emirados Árabes','GB':'Reino Unido','US':'Estados Unidos',
  'UY':'Uruguai','UZ':'Uzbequistão','VU':'Vanuatu','VE':'Venezuela','VN':'Vietnã',
  'YE':'Iêmen','ZM':'Zâmbia','ZW':'Zimbábue','HK':'Hong Kong','MO':'Macau',
  'TW':'Taiwan','PS':'Palestina','XK':'Kosovo','??':'Desconhecido',
}};

function countryName(cc) {{
  if (!cc) return 'Desconhecido';
  return COUNTRY_NAMES[cc.toUpperCase()] || cc.toUpperCase();
}}

function renderPaises(from, to) {{
  const bk = BOOKINGS.filter(b => b.d >= from && b.d <= to && b.s === 'CONFIRMED');
  const paises = {{}};
  let totalBookings = 0, viaTel = 0;
  for (const b of bk) {{
    const cc = b.cc || '??';
    if (b.ccf === 't') viaTel++;
    if (!paises[cc]) paises[cc] = {{ordens:0, pax:0, receita:0}};
    paises[cc].ordens++;
    paises[cc].pax += (b.px || 1);
    paises[cc].receita += b.v;
    totalBookings++;
  }}
  const sorted = Object.entries(paises).sort((a,b) => b[1].ordens - a[1].ordens).slice(0,20);
  const tbody = document.getElementById('paises-body');
  if (!tbody) return;
  const nota = document.getElementById('paises-nota');
  if (nota) {{
    const desc = (paises['??'] || {{}}).ordens || 0, p = x => totalBookings ? (x / totalBookings * 100).toFixed(1) + '%' : '0%';
    nota.innerHTML = `📞 ${{viaTel}} reservas (${{p(viaTel)}}) sem país no Rezdy tiveram o país deduzido pelo DDI do telefone · ❓ ${{desc}} (${{p(desc)}}) seguem sem país nem telefone válido.<br>Para zerar: ao lançar reserva interna, preencher o <b>País</b> do cliente no Rezdy (ou o telefone com +DDI).`;
  }}
  tbody.innerHTML = sorted.map(([cc, v]) => {{
    const flag = countryFlag(cc);
    const pct  = totalBookings ? (v.ordens/totalBookings*100).toFixed(1) : '0.0';
    return `<tr>
      <td><span style="margin-right:6px">${{flag}}</span>${{countryName(cc)}}</td>
      <td style="text-align:right;font-weight:600">${{v.ordens}}</td>
      <td style="text-align:right;color:#94a3b8">${{v.pax}}</td>
      <td style="text-align:right">${{fBRL(v.receita)}}</td>
      <td style="text-align:right">
        <div style="display:flex;align-items:center;gap:6px;justify-content:flex-end">
          <div style="background:#6366f1;height:6px;border-radius:3px;width:${{Math.round(parseFloat(pct)*.8)}}px"></div>
          ${{pct}}%
        </div>
      </td>
    </tr>`;
  }}).join('');

  // Top clientes
  const clientes = {{}};
  for (const b of bk) {{
    const k = b.n.slice(0,4) + '…'; // anonimizado por pedido
  }}
  // Agrega por hash simples da ordem (top 15 por receita)
  const clienteMap = {{}};
  for (const b of BOOKINGS.filter(x => x.d >= from && x.d <= to && x.s === 'CONFIRMED')) {{
    const key = b.n;
    if (!clienteMap[key]) clienteMap[key] = {{n: b.n, cc: b.cc, ordens:0, pax:0, receita:0}};
    clienteMap[key].ordens++;
    clienteMap[key].pax   += (b.px||1);
    clienteMap[key].receita += b.v;
  }}
  // Rezdy: cada booking é 1 cliente, mas repetidos têm mesmo orderNumber
  // Top por receita
  const topCli = Object.values(clienteMap).sort((a,b)=>b.receita-a.receita).slice(0,15);
  const tbody2 = document.getElementById('top-clientes-body');
  if (tbody2) {{
    tbody2.innerHTML = topCli.map((c,i) => {{
      const flag = countryFlag(c.cc);
      return `<tr>
        <td style="font-family:monospace;font-size:.78rem">${{c.n}}</td>
        <td><span style="margin-right:6px">${{flag}}</span>${{countryName(c.cc)}}</td>
        <td style="text-align:right">${{c.ordens}}</td>
        <td style="text-align:right;color:#94a3b8">${{c.pax}}</td>
        <td style="text-align:right;font-weight:600;color:#22c55e">${{fBRL(c.receita)}}</td>
      </tr>`;
    }}).join('');
  }}
}}

function filtrarPorVendedor(nome) {{
  const sel = document.getElementById('book-filter-vendedor');
  if (!sel) return;
  sel.value = nome;
  renderBookings(currentFrom, currentTo);
  sel.scrollIntoView({{behavior:'smooth', block:'center'}});
}}

function populateVendedorFilter() {{
  const sel = document.getElementById('book-filter-vendedor');
  if (!sel) return;
  const vendedores = [...new Set(BOOKINGS.concat(BOOKINGS_VEND_EXTRA).filter(b => b.vend).map(b => b.vend))].sort();
  sel.innerHTML = '<option value="">Todos vendedores</option>' +
    vendedores.map(v => `<option value="${{escHtml(v)}}">${{escHtml(v)}}</option>`).join('');
}}

// ─── Bookings & Fulfilments × Chuva (Open-Meteo) ─────────────────────────────
const CLIMA_STATUS = [
  {{k:'Seco',     cor:'rgba(148,163,184,.25)'}},
  {{k:'Traço',    cor:'rgba(148,163,184,.55)'}},
  {{k:'Fraca',    cor:'rgba(125,211,252,.75)'}},
  {{k:'Moderada', cor:'rgba(59,130,246,.85)'}},
  {{k:'Forte',    cor:'rgba(30,64,175,.95)'}},
];
const _climaCache = {{}};
let _climaMetrica = 'bk', _climaFrom = '', _climaTo = '', _climaBase = 'periodo';
const _climaSeries = {{bk:true, ff:true, chuva:true}};
const _climaSt = new Set(['Seco','Traço','Fraca','Moderada','Forte']);
let _climaDraw = null, _climaAgreg = 'dia';
function setClimaAgreg(a) {{
  _climaAgreg = a;
  ['dia','semana','mes'].forEach(v => {{ const b = document.getElementById('clima-ag-' + v); if (b) b.classList.toggle('active', v === a); }});
  const det = document.getElementById('clima-dia'); if (det) det.style.display = 'none';
  drawClimaChart();
}}
function climaToggleSerie(k) {{ _climaSeries[k] = !_climaSeries[k]; drawClimaChart(); }}
function climaToggleStatus(k) {{
  if (_climaSt.has(k)) _climaSt.delete(k); else _climaSt.add(k);
  drawClimaChart();
}}
function climaFiltroRapido(tipo) {{
  const grupos = {{todos:['Seco','Traço','Fraca','Moderada','Forte'], chuva:['Fraca','Moderada','Forte'], forte:['Forte'], seco:['Seco','Traço']}};
  _climaSt.clear(); (grupos[tipo] || grupos.todos).forEach(k => _climaSt.add(k));
  drawClimaChart();
}}
function setClimaBase(b) {{
  _climaBase = b;
  ['periodo','historico'].forEach(v => {{ const e = document.getElementById('clima-base-' + v); if (e) e.classList.toggle('active', v === b); }});
  renderClima(_climaFrom, _climaTo);
}}
function climaStatus(mm, maxH) {{
  if (!mm) return 'Seco';
  if (maxH < 0.5) return 'Traço';
  if (maxH < 1) return 'Fraca';
  if (maxH < 2) return 'Moderada';
  return 'Forte';
}}
function setClimaMetrica(m) {{
  _climaMetrica = m;
  ['bk','pax'].forEach(v => {{ const b = document.getElementById('clima-btn-' + v); if (b) b.classList.toggle('active', v === m); }});
  renderClima(_climaFrom, _climaTo);
}}
async function buscarClima(from, to) {{
  const addD = (d, n) => {{ const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() + n); return x.toISOString().slice(0,10); }};
  const lim = addD(HOJE, 15);
  const fim = to > lim ? lim : to;
  const chave = from + '|' + fim;
  if (_climaCache[chave]) return _climaCache[chave];
  const base = 'latitude=-22.97&longitude=-43.21&daily=precipitation_sum,cloud_cover_mean&hourly=precipitation&timezone=America%2FSao_Paulo';
  const partes = [];
  // últimos ~3 meses: API de previsão (mesma fonte do card de chuva); antes disso: histórico
  const corte = addD(HOJE, -90);
  if (from >= corte) partes.push(`https://api.open-meteo.com/v1/forecast?${{base}}&start_date=${{from}}&end_date=${{fim}}`);
  else if (from <= HOJE) partes.push(`https://historical-forecast-api.open-meteo.com/v1/forecast?${{base}}&start_date=${{from}}&end_date=${{fim < HOJE ? fim : HOJE}}`);
  if (from < corte && fim > HOJE) partes.push(`https://api.open-meteo.com/v1/forecast?${{base}}&start_date=${{from > HOJE ? from : addD(HOJE, 1)}}&end_date=${{fim}}`);
  const dias = {{}};
  for (const url of partes) {{
    const r = await fetch(url);
    if (!r.ok) throw new Error('Open-Meteo ' + r.status);
    const j = await r.json();
    const maxH = {{}};
    (j.hourly?.time || []).forEach((t, i) => {{ const d = t.slice(0,10), v = j.hourly.precipitation[i] || 0; if (v > (maxH[d] || 0)) maxH[d] = v; }});
    (j.daily?.time || []).forEach((d, i) => {{
      const mm = j.daily.precipitation_sum[i];
      if (mm == null) return;
      dias[d] = {{mm, nuv: j.daily.cloud_cover_mean[i], maxH: maxH[d] || 0, st: climaStatus(mm, maxH[d] || 0), prev: d > HOJE}};
    }});
  }}
  return (_climaCache[chave] = dias);
}}
async function renderClima(from, to) {{
  if (!document.getElementById('chartClima')) return;
  _climaFrom = from; _climaTo = to;
  const sub = document.getElementById('clima-sub');
  let clima;
  try {{ clima = await buscarClima(from, to); }}
  catch (e) {{
    if (sub) sub.textContent = 'Não foi possível carregar a chuva (Open-Meteo) agora — tente recarregar a página.';
    return;
  }}
  if (from !== _climaFrom || to !== _climaTo) return;  // período mudou enquanto carregava
  const pax = _climaMetrica === 'pax';
  const n = b => pax ? (b.px || 1) : 1;
  const bookMap = {{}}, fulfMap = {{}};
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED') continue;
    if (b.d >= from && b.d <= to) bookMap[b.d] = (bookMap[b.d] || 0) + n(b);
    if (b.t && b.t >= from && b.t <= to) fulfMap[b.t] = (fulfMap[b.t] || 0) + n(b);
  }}
  const dias = [];
  for (let d = new Date(from + 'T12:00:00'); d.toISOString().slice(0,10) <= to; d.setDate(d.getDate() + 1)) dias.push(d.toISOString().slice(0,10));
  setText('clima-th-bk', (pax ? 'PAX reservados' : 'Bookings') + ' / dia');
  setText('clima-th-ff', (pax ? 'PAX voados' : 'Fulfilments') + ' / dia');
  _climaDraw = {{dias, clima, bookMap, fulfMap, pax}};
  const det = document.getElementById('clima-dia'); if (det) det.style.display = 'none';
  drawClimaChart();

  const passados = dias.filter(d => d <= HOJE && clima[d]);
  const prev = dias.filter(d => clima[d] && clima[d].prev).length;
  const mmTot = passados.reduce((t, d) => t + clima[d].mm, 0);
  const chuvosos = passados.filter(d => ['Fraca','Moderada','Forte'].includes(clima[d].st)).length;
  setText('clima-sub', `Chuva na Lagoa (Open-Meteo): ${{mmTot.toLocaleString('pt-BR', {{maximumFractionDigits:1}})}} mm em ${{passados.length}} dias · ${{chuvosos}} dias de chuva (fraca, moderada ou forte)` + (prev ? ` · ${{prev}} dias de previsão (ponto laranja)` : ''));
  await renderClimaImpacto(pax, n);
}}

function drawClimaChart() {{
  if (!_climaDraw) return;
  const {{dias, clima, bookMap, fulfMap, pax}} = _climaDraw;
  const cor = st => (CLIMA_STATUS.find(x => x.k === st) || CLIMA_STATUS[0]).cor;
  const lblBk = pax ? 'Reservas feitas (PAX)' : 'Reservas feitas';
  const lblFf = pax ? 'PAX Fulfilments' : 'Fulfilments (voos)';
  // dia visível = status ativo (dias sem dado de clima ficam visíveis só com "Todos")
  const vis = d => clima[d] ? _climaSt.has(clima[d].st) : _climaSt.size === 5;
  const nVis = dias.filter(vis).length;
  const chip = (ativo, onclick, amostra, texto) =>
    `<button onclick="${{onclick}}" title="Clique para ${{ativo ? 'esconder' : 'mostrar'}}" style="display:inline-flex;align-items:center;gap:5px;background:${{ativo ? 'var(--surface2)' : 'transparent'}};border:1px solid ${{ativo ? 'var(--border)' : 'rgba(51,65,85,.5)'}};border-radius:999px;padding:2px 9px;color:${{ativo ? '#cbd5e1' : '#64748b'}};font-size:.72rem;cursor:pointer;${{ativo ? '' : 'text-decoration:line-through;'}}">${{amostra}}${{texto}}</button>`;
  const qtd = k => dias.filter(d => clima[d] && clima[d].st === k).length;
  document.getElementById('clima-legenda').innerHTML =
    chip(_climaSeries.bk, "climaToggleSerie('bk')", '<i style="display:inline-block;width:10px;height:10px;background:rgba(99,102,241,.65);border-radius:2px"></i>', lblBk) +
    chip(_climaSeries.ff, "climaToggleSerie('ff')", '<i style="display:inline-block;width:10px;height:10px;background:rgba(6,182,212,.75);border-radius:2px"></i>', lblFf) +
    chip(_climaSeries.chuva, "climaToggleSerie('chuva')", '<i style="display:inline-block;width:16px;height:2px;background:#93c5fd"></i>', 'Chuva (mm)') +
    '<span style="width:1px;background:var(--border);margin:0 2px"></span>' +
    CLIMA_STATUS.map(x => chip(_climaSt.has(x.k), `climaToggleStatus('${{x.k}}')`, `<i style="display:inline-block;width:10px;height:10px;background:${{x.cor}};border-radius:2px"></i>`, `${{x.k}} (${{qtd(x.k)}})`)).join('') +
    `<span style="align-self:center;margin-left:4px">${{nVis}} de ${{dias.length}} dias</span>`;
  const MESES = ['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'];
  const MESES_L = ['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
  const chave = d => {{
    if (_climaAgreg === 'mes') return d.slice(0,7);
    if (_climaAgreg === 'semana') {{ const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() - x.getDay()); return x.toISOString().slice(0,10); }}
    return d;
  }};
  const ordemSt = st => CLIMA_STATUS.findIndex(x => x.k === st);
  const baldes = [];
  for (const d of dias) {{
    const k = chave(d);
    let b = baldes[baldes.length - 1];
    if (!b || b.k !== k) baldes.push(b = {{k, dias:[], vis:[], bk:0, ff:0, mm:0, temClima:false, chuva:0, pior:null, prev:0}});
    b.dias.push(d);
    if (!vis(d)) continue;
    b.vis.push(d); b.bk += bookMap[d] || 0; b.ff += fulfMap[d] || 0;
    const c = clima[d];
    if (c) {{
      b.temClima = true; b.mm += c.mm;
      if (['Fraca','Moderada','Forte'].includes(c.st)) b.chuva++;
      if (b.pior == null || ordemSt(c.st) > ordemSt(b.pior)) b.pior = c.st;
      if (c.prev) b.prev++;
    }}
  }}
  const dm = d => d.slice(8,10) + '/' + d.slice(5,7);
  const rotulo = b => _climaAgreg === 'mes' ? MESES[+b.k.slice(5,7) - 1] + '/' + b.k.slice(2,4) : _climaAgreg === 'semana' ? 'sem ' + dm(b.k) : fAxis(b.k);
  const titulo = b => _climaAgreg === 'mes' ? MESES_L[+b.k.slice(5,7) - 1] + '/' + b.k.slice(0,4)
    : _climaAgreg === 'semana' ? `Semana de ${{dm(b.dias[0])}} a ${{dm(b.dias[b.dias.length - 1])}}` : b.k.slice(8,10) + '/' + b.k.slice(5,7) + '/' + b.k.slice(0,4);
  const umDia = _climaAgreg === 'dia';
  const mm1 = v => +v.toFixed(1);
  makeChart('chartClima', {{
    type: 'bar',
    data: {{
      labels: baldes.map(rotulo),
      datasets: [
        {{ label:lblBk, hidden:!_climaSeries.bk, data:baldes.map(b => b.vis.length ? b.bk : null), backgroundColor:'rgba(99,102,241,.7)', borderRadius:3, yAxisID:'y', order:2 }},
        {{ label:lblFf, hidden:!_climaSeries.ff, data:baldes.map(b => b.vis.length ? b.ff : null), backgroundColor:'rgba(6,182,212,.75)', borderRadius:3, yAxisID:'y', order:2 }},
        {{ label: umDia ? 'Chuva (mm)' : 'Chuva no período (mm)', hidden:!_climaSeries.chuva, type:'line', data:baldes.map(b => b.temClima ? mm1(b.mm) : null), yAxisID:'y1', order:1,
           borderColor:'#93c5fd', backgroundColor:'rgba(147,197,253,.12)', fill:true, tension:0.3, borderWidth:2, spanGaps:false,
           pointRadius:baldes.map(b => b.mm ? (umDia ? 3.5 : 4.5) : 2), pointHoverRadius:7,
           pointBackgroundColor:baldes.map(b => b.pior ? cor(b.pior) : 'transparent'),
           pointBorderColor:baldes.map(b => b.prev ? '#f59e0b' : '#93c5fd'), pointBorderWidth:baldes.map(b => b.prev ? 2 : 1) }},
      ]
    }},
    options: {{
      responsive:true, interaction:{{mode:'index', intersect:false}},
      onClick: (ev, els, chart) => {{
        const pts = chart.getElementsAtEventForMode(ev, 'index', {{intersect:false}}, true);
        if (!pts.length) return;
        const b = baldes[pts[0].index];
        if (umDia) climaDetalheDia(b.k); else climaDetalheBalde(b, titulo(b));
      }},
      plugins:{{
        legend:{{display:false}},
        tooltip:{{callbacks:{{
          title: it => titulo(baldes[it[0].dataIndex]),
          label: c => c.dataset.yAxisID === 'y1' ? ` Chuva: ${{(c.raw ?? 0).toLocaleString('pt-BR')}} mm` : ` ${{c.dataset.label}}: ${{c.raw}}`,
          footer: it => {{
            const b = baldes[it[0].dataIndex];
            if (umDia) {{ const c = clima[b.k]; return [c ? `${{c.st}} · pico ${{c.maxH.toLocaleString('pt-BR')}} mm/h · nuvens ${{c.nuv}}%${{c.prev ? ' · PREVISÃO' : ''}}` : 'sem dado de clima', 'Clique para ver o detalhe do dia']; }}
            return [`${{b.chuva}} de ${{b.vis.length}} dias com chuva` + (b.pior ? ` · mais forte: ${{b.pior}}` : '') + (b.prev ? ` · ${{b.prev}} dia(s) de previsão` : ''), 'Clique para ver os dias'];
          }},
        }}}}
      }},
      scales:{{
        x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:18}}}},
        y:{{grid:{{color:'rgba(51,65,85,.4)'}}, beginAtZero:true, title:{{display:true, text: pax ? 'PAX' : 'Reservas / voos'}}}},
        y1:{{position:'right', beginAtZero:true, grid:{{display:false}}, title:{{display:true, text: umDia ? 'Chuva (mm)' : 'Chuva no período (mm)'}}}}
      }}
    }}
  }});
}}

function climaDetalheBalde(b, titulo) {{
  const box = document.getElementById('clima-dia');
  if (!box || !_climaDraw) return;
  const {{clima, bookMap, fulfMap, pax}} = _climaDraw;
  const dec1 = v => v.toLocaleString('pt-BR', {{minimumFractionDigits:1, maximumFractionDigits:1}});
  const item = (lbl, val) => `<div><div class="kpi-label">${{lbl}}</div><div style="font-weight:600;font-size:.95rem">${{val}}</div></div>`;
  const cor = st => (CLIMA_STATUS.find(x => x.k === st) || CLIMA_STATUS[0]).cor;
  const sem = ['dom','seg','ter','qua','qui','sex','sáb'];
  const linhas = b.vis.map(d => {{
    const c = clima[d];
    return `<tr style="cursor:pointer" onclick="climaDetalheDia('${{d}}')" title="Ver o detalhe do dia">
      <td>${{d.slice(8,10)}}/${{d.slice(5,7)}} <span style="color:#64748b">${{sem[new Date(d + 'T12:00:00').getDay()]}}</span></td>
      <td>${{c ? `<span style="display:inline-block;width:9px;height:9px;background:${{cor(c.st)}};border-radius:2px;margin-right:5px"></span>${{c.st}}${{c.prev ? ' <span style="color:var(--amber)">(prev.)</span>' : ''}}` : '—'}}</td>
      <td style="text-align:right">${{c ? c.mm.toLocaleString('pt-BR') + ' mm' : '—'}}</td>
      <td style="text-align:right">${{bookMap[d] || 0}}</td>
      <td style="text-align:right;color:var(--cyan)">${{fulfMap[d] || 0}}</td>
    </tr>`;
  }}).join('');
  const n = b.vis.length || 1;
  box.style.display = '';
  box.innerHTML = `<div class="card" style="background:var(--surface2)">
    <div class="flex items-center justify-between flex-wrap gap-2" style="margin-bottom:10px">
      <div style="font-weight:600;font-size:.85rem">📅 ${{titulo}}</div>
      <button onclick="document.getElementById('clima-dia').style.display='none'" style="background:transparent;border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:2px 10px;font-size:.72rem;cursor:pointer">✕ Fechar</button>
    </div>
    <div class="grid grid-cols-2 md:grid-cols-6 gap-3" style="margin-bottom:12px">
      ${{item('Dias (visíveis)', b.vis.length)}}
      ${{item('Dias com chuva', `${{b.chuva}} (${{Math.round(b.chuva / n * 100)}}%)`)}}
      ${{item('Chuva no período', dec1(b.mm) + ' mm')}}
      ${{item('Mais forte', b.pior || '—')}}
      ${{item(pax ? 'PAX reservados' : 'Reservas feitas', `${{b.bk}} · ${{dec1(b.bk / n)}}/dia`)}}
      ${{item(pax ? 'PAX voados' : 'Voos (fulfilments)', `${{b.ff}} · ${{dec1(b.ff / n)}}/dia`)}}
    </div>
    <div style="overflow-x:auto;max-height:260px;overflow-y:auto"><table>
      <thead><tr><th>Dia</th><th>Status</th><th style="text-align:right">Chuva</th><th style="text-align:right">${{pax ? 'PAX reserv.' : 'Reservas'}}</th><th style="text-align:right">${{pax ? 'PAX voados' : 'Voos'}}</th></tr></thead>
      <tbody>${{linhas || '<tr><td colspan="5" style="color:#94a3b8">Nenhum dia visível com os filtros atuais</td></tr>'}}</tbody>
    </table></div>
    <div style="font-size:.7rem;color:#64748b;margin-top:6px">Clique num dia da lista para ver o detalhe.</div>
  </div>`;
}}

function climaDetalheDia(d) {{
  const box = document.getElementById('clima-dia');
  if (!box || !_climaDraw) return;
  const c = _climaDraw.clima[d];
  const feitas = BOOKINGS.filter(b => b.s === 'CONFIRMED' && b.d === d);
  const voadas = BOOKINGS.filter(b => b.s === 'CONFIRMED' && b.t === d);
  const soma = (a, k) => a.reduce((t, b) => t + (b[k] || 0), 0);
  const prods = {{}};
  for (const b of voadas) prods[b.p] = (prods[b.p] || 0) + 1;
  const sem = ['domingo','segunda','terça','quarta','quinta','sexta','sábado'][new Date(d + 'T12:00:00').getDay()];
  const item = (lbl, val) => `<div><div class="kpi-label">${{lbl}}</div><div style="font-weight:600;font-size:.95rem">${{val}}</div></div>`;
  box.style.display = '';
  box.innerHTML = `<div class="card" style="background:var(--surface2)">
    <div class="flex items-center justify-between flex-wrap gap-2" style="margin-bottom:10px">
      <div style="font-weight:600;font-size:.85rem">📅 ${{d.slice(8,10)}}/${{d.slice(5,7)}}/${{d.slice(0,4)}} · ${{sem}}${{c && c.prev ? ' · <span style="color:var(--amber)">previsão</span>' : ''}}</div>
      <button onclick="document.getElementById('clima-dia').style.display='none'" style="background:transparent;border:1px solid var(--border);color:var(--sub);border-radius:6px;padding:2px 10px;font-size:.72rem;cursor:pointer">✕ Fechar</button>
    </div>
    <div class="grid grid-cols-2 md:grid-cols-6 gap-3">
      ${{item('Status', c ? c.st : '—')}}
      ${{item('Chuva', c ? c.mm.toLocaleString('pt-BR') + ' mm' : '—')}}
      ${{item('Pico por hora', c ? c.maxH.toLocaleString('pt-BR') + ' mm/h' : '—')}}
      ${{item('Nuvens', c ? c.nuv + '%' : '—')}}
      ${{item('Reservas feitas', `${{feitas.length}} · ${{soma(feitas, 'px')}} pax · ${{fBRL(soma(feitas, 'v'))}}`)}}
      ${{item('Voos (fulfilments)', `${{voadas.length}} · ${{soma(voadas, 'px')}} pax`)}}
    </div>
    <div style="font-size:.72rem;color:#94a3b8;margin-top:10px">${{Object.keys(prods).length ? 'Voados no dia: ' + Object.entries(prods).sort((a, b) => b[1] - a[1]).map(([p, q]) => `${{escHtml(p)}} (${{q}})`).join(' · ') : 'Nenhum voo confirmado nesta data.'}}</div>
  </div>`;
}}

async function renderClimaImpacto(pax, n) {{
  // Base: período do calendário ou histórico completo; hoje fica de fora (dia incompleto)
  const ontem = (() => {{ const x = new Date(HOJE + 'T12:00:00'); x.setDate(x.getDate() - 1); return x.toISOString().slice(0,10); }})();
  const ini = _climaBase === 'historico' ? '2025-01-01' : _climaFrom;
  const fim = _climaBase === 'historico' ? ontem : (_climaTo < ontem ? _climaTo : ontem);
  const tb = document.getElementById('clima-tbody');
  if (ini > fim) {{ tb.innerHTML = `<tr><td colspan="11" style="text-align:center;color:#94a3b8;padding:12px">Sem dias passados no período</td></tr>`; return; }}
  let clima;
  try {{ clima = await buscarClima(ini, fim); }} catch (e) {{ setText('clima-status', 'Não foi possível carregar o histórico de chuva agora.'); return; }}
  const bk = {{}}, ff = {{}};
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED') continue;
    if (b.d >= ini && b.d <= fim) bk[b.d] = (bk[b.d] || 0) + n(b);
    if (b.t && b.t >= ini && b.t <= fim) ff[b.t] = (ff[b.t] || 0) + n(b);
  }}
  const dias = [];
  for (let d = new Date(ini + 'T12:00:00'); d.toISOString().slice(0,10) <= fim; d.setDate(d.getDate() + 1)) {{
    const k = d.toISOString().slice(0,10);
    if (clima[k]) dias.push({{d:k, dow:d.getDay(), c:clima[k], bk:bk[k] || 0, ff:ff[k] || 0}});
  }}
  // média por dia da semana (controle de sazonalidade semanal)
  const dowM = [0,1,2,3,4,5,6].map(w => {{ const x = dias.filter(r => r.dow === w); return {{bk: x.reduce((t, r) => t + r.bk, 0) / (x.length || 1), ff: x.reduce((t, r) => t + r.ff, 0) / (x.length || 1)}}; }});
  const g = {{}};
  for (const r of dias) {{
    const a = g[r.c.st] || (g[r.c.st] = {{dias:0, mm:0, nuv:0, bk:0, ff:0, zero:0, rbk:0, rff:0, nbk:0, nff:0}});
    a.dias++; a.mm += r.c.mm; a.nuv += r.c.nuv || 0; a.bk += r.bk; a.ff += r.ff;
    if (!r.ff) a.zero++;
    if (dowM[r.dow].bk) {{ a.rbk += r.bk / dowM[r.dow].bk; a.nbk++; }}
    if (dowM[r.dow].ff) {{ a.rff += r.ff / dowM[r.dow].ff; a.nff++; }}
  }}
  const secos = dias.filter(r => ['Seco','Traço'].includes(r.c.st));
  const base = {{bk: secos.reduce((t, r) => t + r.bk, 0) / (secos.length || 1), ff: secos.reduce((t, r) => t + r.ff, 0) / (secos.length || 1)}};
  const dec1 = v => v.toLocaleString('pt-BR', {{minimumFractionDigits:1, maximumFractionDigits:1}});
  const pctTxt = v => v == null || !isFinite(v) ? '—' : (v > 0 ? '+' : '') + Math.round(v) + '%';
  const pctCor = v => v == null || !isFinite(v) ? '#94a3b8' : v < -5 ? 'var(--red)' : v > 5 ? 'var(--green)' : '#94a3b8';
  const st = CLIMA_STATUS.filter(x => g[x.k]);
  const linha = x => {{
    const a = g[x.k], bkd = a.bk / a.dias, ffd = a.ff / a.dias, eSeco = ['Seco','Traço','Sem chuva'].includes(x.k);
    const vb = eSeco ? null : (bkd / base.bk - 1) * 100, vf = eSeco ? null : (ffd / base.ff - 1) * 100;
    const wb = a.nbk ? (a.rbk / a.nbk - 1) * 100 : null, wf = a.nff ? (a.rff / a.nff - 1) * 100 : null;
    return `<tr>
      <td><span style="display:inline-block;width:10px;height:10px;background:${{x.cor}};border-radius:2px;margin-right:6px"></span>${{x.k}}</td>
      <td style="text-align:right">${{a.dias}}</td>
      <td style="text-align:right">${{dec1(a.mm / a.dias)}} mm</td>
      <td style="text-align:right;color:#94a3b8">${{Math.round(a.nuv / a.dias)}}%</td>
      <td style="text-align:right">${{dec1(bkd)}}</td>
      <td style="text-align:right;color:${{pctCor(vb)}}">${{eSeco ? 'base' : pctTxt(vb)}}</td>
      <td style="text-align:right;color:${{pctCor(wb)}}">${{pctTxt(wb)}}</td>
      <td style="text-align:right;font-weight:600;color:var(--cyan)">${{dec1(ffd)}}</td>
      <td style="text-align:right;color:${{pctCor(vf)}}">${{eSeco ? 'base' : pctTxt(vf)}}</td>
      <td style="text-align:right;color:${{pctCor(wf)}}">${{pctTxt(wf)}}</td>
      <td style="text-align:right;color:${{a.zero ? 'var(--amber)' : '#94a3b8'}}">${{a.zero}} (${{Math.round(a.zero / a.dias * 100)}}%)</td>
    </tr>`;
  }};
  const juntar = ks => ks.reduce((t, k) => {{ const a = g[k]; if (a) for (const c in t) t[c] += a[c]; return t; }}, {{dias:0, mm:0, nuv:0, bk:0, ff:0, zero:0, rbk:0, rff:0, nbk:0, nff:0}});
  g['Sem chuva'] = juntar(['Seco','Traço']);
  g['Chuva'] = juntar(['Fraca','Moderada','Forte']);
  const totais = [{{k:'Sem chuva', cor:'rgba(148,163,184,.45)'}}, {{k:'Chuva', cor:'rgba(59,130,246,.9)'}}].filter(x => g[x.k].dias);
  tb.innerHTML = st.map(linha).join('') + totais.map((x, i) => linha(x).replace('<tr>', `<tr style="font-weight:700;${{i ? '' : 'border-top:2px solid var(--border);'}}">`)).join('');

  // Correlação (Pearson) chuva × bookings / voos
  const pearson = (xs, ys) => {{
    const k = xs.length; if (k < 3) return null;
    const mx = xs.reduce((a, b) => a + b, 0) / k, my = ys.reduce((a, b) => a + b, 0) / k;
    let sxy = 0, sxx = 0, syy = 0;
    for (let i = 0; i < k; i++) {{ sxy += (xs[i]-mx)*(ys[i]-my); sxx += (xs[i]-mx)**2; syy += (ys[i]-my)**2; }}
    return sxx && syy ? sxy / Math.sqrt(sxx * syy) : null;
  }};
  const mm = dias.map(r => r.c.mm);
  const rBk = pearson(mm, dias.map(r => r.bk)), rFf = pearson(mm, dias.map(r => r.ff));
  const chuva = dias.filter(r => ['Fraca','Moderada','Forte'].includes(r.c.st));
  const ffChuva = chuva.length ? chuva.reduce((t, r) => t + r.ff, 0) / chuva.length : null;
  const bkChuva = chuva.length ? chuva.reduce((t, r) => t + r.bk, 0) / chuva.length : null;
  const perdaVoos = ffChuva != null ? (base.ff - ffChuva) * chuva.length : null;
  const rTxt = r => r == null ? '—' : r.toLocaleString('pt-BR', {{maximumFractionDigits:2, minimumFractionDigits:2}});
  const rLeit = r => r == null ? '' : Math.abs(r) < 0.1 ? 'sem relação' : Math.abs(r) < 0.3 ? (r < 0 ? 'relação fraca negativa' : 'relação fraca positiva') : Math.abs(r) < 0.5 ? (r < 0 ? 'relação moderada negativa' : 'relação moderada positiva') : (r < 0 ? 'relação forte negativa' : 'relação forte positiva');
  const card = (lbl, val, sub, cor) => `<div class="card" style="background:var(--surface2)"><div class="kpi-label">${{lbl}}</div><div class="kpi-val" style="font-size:1.25rem;color:${{cor || 'var(--text)'}}">${{val}}</div><div class="kpi-delta">${{sub}}</div></div>`;
  document.getElementById('clima-insights').innerHTML =
    card(`${{pax ? 'PAX voados' : 'Voos'}} em dia de chuva`, ffChuva == null ? '—' : pctTxt((ffChuva / base.ff - 1) * 100), ffChuva == null ? 'sem dias de chuva' : `${{dec1(ffChuva)}}/dia vs ${{dec1(base.ff)}} em dia sem chuva`, ffChuva != null && ffChuva < base.ff ? 'var(--red)' : 'var(--green)') +
    card(`${{pax ? 'PAX reservados' : 'Bookings'}} em dia de chuva`, bkChuva == null ? '—' : pctTxt((bkChuva / base.bk - 1) * 100), bkChuva == null ? 'sem dias de chuva' : `${{dec1(bkChuva)}}/dia vs ${{dec1(base.bk)}} em dia sem chuva`, bkChuva != null && bkChuva < base.bk ? 'var(--red)' : 'var(--green)') +
    card('Correlação chuva × voos', rTxt(rFf), `${{rLeit(rFf)}} · bookings: ${{rTxt(rBk)}} (${{rLeit(rBk)}})`, 'var(--cyan)') +
    card(`${{pax ? 'PAX' : 'Voos'}} a menos com chuva`, perdaVoos == null ? '—' : fN(Math.max(0, perdaVoos)), `em ${{chuva.length}} dias de chuva (vs média de dia sem chuva)`, 'var(--amber)');

  const fmtD = d => d.slice(8,10) + '/' + d.slice(5,7) + '/' + d.slice(2,4);
  setText('clima-status', `Base: ${{dias.length}} dias (${{fmtD(ini)}} a ${{fmtD(fim)}}; hoje fica de fora por estar incompleto). "Sem chuva" = Seco + Traço; "Chuva" = Fraca + Moderada + Forte. Dia sem chuva: ${{dec1(base.bk)}} ${{pax ? 'PAX reservados' : 'bookings'}} e ${{dec1(base.ff)}} ${{pax ? 'PAX voados' : 'voos'}} por dia. "vs mesmo dia da semana" compara cada dia com a média do mesmo dia da semana na base, para tirar o efeito de fim de semana. Correlação não prova causa: temporada, feriados e campanhas também mexem nos números.`);
}}

function toggleVendPerf(forcar) {{
  const body = document.getElementById('vend-perf-body');
  const fechado = forcar !== undefined ? forcar : body.style.display !== 'none';
  body.style.display = fechado ? 'none' : '';
  document.getElementById('vend-perf-seta').textContent = fechado ? '▶' : '▼';
  try {{ localStorage.setItem('vendPerfFechado', fechado ? '1' : '0'); }} catch (e) {{}}
}}

function renderVendPerf(from, to) {{
  const tbody = document.getElementById('vend-perf-tbody');
  if (!tbody) return;
  if (!renderVendPerf.iniciado) {{
    renderVendPerf.iniciado = true;
    try {{ if (localStorage.getItem('vendPerfFechado') === '1') toggleVendPerf(true); }} catch (e) {{}}
  }}
  const fR = v => 'R$ ' + Math.round(v).toLocaleString('pt-BR');
  const dec = (v, n) => v.toFixed(n).replace('.', ',');
  const div = (a, b) => b ? a / b : 0;
  const novo = () => ({{bk:0, px:0, v:0, ex:0, foc:0, focBk:0, cup:0, exd:{{}}}});
  const ag = {{}}, tot = novo();
  for (const b of BOOKINGS) {{
    if (b.d < from || b.d > to || b.s !== 'CONFIRMED' || !b.vend) continue;
    for (const a of [ag[b.vend] || (ag[b.vend] = novo()), tot]) {{
      a.bk++; a.px += (b.px || 1); a.v += b.v;
      a.ex += (b.ex || 0); a.foc += (b.foc || 0); a.cup += (b.cup || 0);
      if (b.foc) a.focBk++;
      if (b.cpn) {{ a.cpns = a.cpns || {{}}; a.cpns[b.cpn] = (a.cpns[b.cpn] || 0) + 1; }}
      for (const [n, q, val] of (b.exd || [])) {{
        const e = a.exd[n] || (a.exd[n] = {{q:0, v:0}});
        e.q += q; e.v += val;
      }}
    }}
  }}
  setText('vp-bk', tot.bk);
  setText('vp-bk-sub', tot.px + ' pax');
  setText('vp-pxbk', dec(div(tot.px, tot.bk), 2));
  setText('vp-vendas', fR(tot.v));
  setText('vp-vendas-sub', 'líquido ' + fR(tot.v - tot.foc - tot.cup));
  setText('vp-ticket', fR(div(tot.v, tot.bk)));
  setText('vp-expax', fR(div(tot.ex, tot.px)));
  setText('vp-expax-sub', fR(tot.ex) + ' em extras');
  setText('vp-foc', fR(tot.foc));
  setText('vp-foc-sub', dec(div(tot.foc, tot.v) * 100, 1) + '% das vendas · ' + tot.focBk + ' bookings');
  const linhas = Object.entries(ag).sort((a, b) => b[1].v - a[1].v);
  if (!linhas.length) {{
    tbody.innerHTML = `<tr><td colspan="14" style="text-align:center;color:#94a3b8;padding:12px">Nenhuma reserva interna no período</td></tr>`;
    const tbE0 = document.getElementById('vend-perf-extra-tbody'); if (tbE0) tbE0.innerHTML = '';
    return;
  }}
  const linha = (nome, a, total) => {{
    const focPct = div(a.foc, a.v) * 100;
    const corFoc = focPct >= 20 ? 'var(--red)' : focPct >= 10 ? 'var(--amber)' : '#94a3b8';
    const st = total ? 'font-weight:700;border-top:2px solid var(--border)' : '';
    return `<tr style="${{st}}">
      <td style="font-weight:600">${{total ? 'Total interno' : escHtml(nome)}}</td>
      <td style="text-align:right;font-weight:600">${{a.bk}}</td>
      <td style="text-align:right;color:#94a3b8">${{a.px}}</td>
      <td style="text-align:right">${{dec(div(a.px, a.bk), 2)}}</td>
      <td style="text-align:right;font-weight:600;color:#22c55e">${{fR(a.v)}}</td>
      <td style="text-align:right">${{fR(div(a.v, a.bk))}}</td>
      <td style="text-align:right;color:#94a3b8">${{fR(a.ex)}}</td>
      <td style="text-align:right;color:var(--cyan)">${{fR(div(a.ex, a.px))}}</td>
      <td style="text-align:right;color:${{a.foc ? 'var(--amber)' : '#94a3b8'}}">${{fR(a.foc)}}</td>
      <td style="text-align:right;color:#94a3b8">${{a.focBk}}</td>
      <td style="text-align:right;color:${{corFoc}}">${{dec(focPct, 1)}}%</td>
      <td style="text-align:right;color:#94a3b8">${{fR(a.cup)}}</td>
      <td style="font-size:.72rem;color:#cbd5e1;white-space:normal;min-width:140px;font-weight:400">${{
        Object.entries(a.cpns || {{}}).sort((x, y) => y[1] - x[1]).map(([c, n]) => `${{escHtml(c)}} (${{n}})`).join(' · ') || '<span style="color:#64748b">—</span>'
      }}</td>
      <td style="text-align:right;font-weight:600">${{fR(a.v - a.foc - a.cup)}}</td>
    </tr>`;
  }};
  tbody.innerHTML = linhas.map(([n, a]) => linha(n, a, false)).join('') + linha('', tot, true);

  // ── Por Extra ──
  const sel = document.getElementById('vend-perf-extra-vend');
  const tbE = document.getElementById('vend-perf-extra-tbody');
  if (!sel || !tbE) return;
  const atual = sel.value;
  sel.innerHTML = '<option value="">Todos vendedores</option>' + linhas.map(([n]) =>
    `<option value="${{escHtml(n)}}"${{n === atual ? ' selected' : ''}}>${{escHtml(n)}}</option>`).join('');
  const filtroV = linhas.some(([n]) => n === atual) ? atual : '';
  const porEx = {{}}, semEx = novo(), totE = novo();
  const soma = (a, b, exV) => {{
    a.bk++; a.px += (b.px || 1); a.v += b.v; a.ex += exV;
    a.foc += (b.foc || 0); a.cup += (b.cup || 0);
    if (b.foc) a.focBk++;
    if (b.cpn) {{ a.cpns = a.cpns || {{}}; a.cpns[b.cpn] = (a.cpns[b.cpn] || 0) + 1; }}
  }};
  for (const b of BOOKINGS) {{
    if (b.d < from || b.d > to || b.s !== 'CONFIRMED' || !b.vend) continue;
    if (filtroV && b.vend !== filtroV) continue;
    soma(totE, b, b.ex || 0);
    if (!b.exd || !b.exd.length) {{ soma(semEx, b, 0); continue; }}
    for (const [n, q, val] of b.exd) {{
      const a = porEx[n] || (porEx[n] = Object.assign(novo(), {{un:0}}));
      soma(a, b, val); a.un += q;
    }}
  }}
  const linhaE = (nome, a, un, estilo) => {{
    const focPct = div(a.foc, a.v) * 100;
    const corFoc = focPct >= 20 ? 'var(--red)' : focPct >= 10 ? 'var(--amber)' : '#94a3b8';
    return `<tr style="${{estilo || ''}}">
      <td style="font-weight:600">${{nome}}</td>
      <td style="text-align:right;font-weight:600;color:var(--cyan)">${{fR(a.ex)}}</td>
      <td style="text-align:right;color:var(--cyan)">${{fR(div(a.ex, a.px))}}</td>
      <td style="text-align:right;color:${{a.foc ? 'var(--amber)' : '#94a3b8'}}">${{fR(a.foc)}}</td>
      <td style="text-align:right;color:#94a3b8">${{a.focBk}}</td>
      <td style="text-align:right;color:${{corFoc}}">${{dec(focPct, 1)}}%</td>
      <td style="text-align:right;color:#94a3b8">${{fR(a.cup)}}</td>
      <td style="font-size:.72rem;color:#cbd5e1;white-space:normal;min-width:140px">${{
        Object.entries(a.cpns || {{}}).sort((x, y) => y[1] - x[1]).map(([c, n]) => `${{escHtml(c)}} (${{n}})`).join(' · ') || '<span style="color:#64748b">—</span>'
      }}</td>
      <td style="text-align:right;font-weight:600">${{fR(a.v - a.foc - a.cup)}}</td>
    </tr>`;
  }};
  const exLinhas = Object.entries(porEx).sort((x, y) => y[1].ex - x[1].ex);
  if (!totE.bk) {{
    tbE.innerHTML = `<tr><td colspan="9" style="text-align:center;color:#94a3b8;padding:12px">Nenhuma reserva interna no período</td></tr>`;
    return;
  }}
  tbE.innerHTML = exLinhas.map(([n, a]) => linhaE(escHtml(n), a, a.un)).join('')
    + linhaE('<span style="color:#94a3b8">Sem extras</span>', semEx, '—')
    + linhaE('Total interno', totE, exLinhas.reduce((t, [, a]) => t + a.un, 0), 'font-weight:700;border-top:2px solid var(--border)');
}}

function renderVendedores(from, to) {{
  const tbody = document.getElementById('vendedores-body');
  if (!tbody) return;
  const internos = BOOKINGS.filter(b => b.d >= from && b.d <= to && b.s === 'CONFIRMED' && b.f === 'INTERNAL' && b.vend);
  const extras   = BOOKINGS_VEND_EXTRA.filter(b => b.d >= from && b.d <= to && b.vend);
  const totalInternos = internos.length;
  const porVendedor = {{}};
  const getVendedor = nome => porVendedor[nome] || (porVendedor[nome] = {{ordens:0, pax:0, receita:0, cancelados:0, onHold:0}});
  for (const b of internos) {{
    const v = getVendedor(b.vend);
    v.ordens++;
    v.pax += (b.px || 1);
    v.receita += b.v;
  }}
  for (const b of extras) {{
    const v = getVendedor(b.vend);
    if (b.s === 'CANCELLED') v.cancelados++;
    else if (b.s === 'ON_HOLD') v.onHold++;
  }}
  const sorted = Object.entries(porVendedor).sort((a,b) => b[1].receita - a[1].receita);
  if (!sorted.length) {{
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:#94a3b8;padding:12px">Nenhuma reserva interna no período</td></tr>`;
    return;
  }}
  tbody.innerHTML = sorted.map(([nome, v]) => {{
    const ticket = v.ordens ? v.receita / v.ordens : 0;
    const pct    = totalInternos ? (v.ordens/totalInternos*100).toFixed(1) : '0.0';
    const nomeAttr = escHtml(nome).replace(/"/g, '&quot;');
    return `<tr onclick="filtrarPorVendedor(&quot;${{nomeAttr}}&quot;)" style="cursor:pointer" title="Clique para ver os pedidos deste vendedor">
      <td style="font-weight:600">${{escHtml(nome)}}</td>
      <td style="text-align:right;font-weight:600">${{v.ordens}}</td>
      <td style="text-align:right;color:#94a3b8">${{v.pax}}</td>
      <td style="text-align:right;font-weight:600;color:#22c55e">${{fBRL(v.receita)}}</td>
      <td style="text-align:right">${{fBRL(ticket)}}</td>
      <td style="text-align:right">
        <div style="display:flex;align-items:center;gap:6px;justify-content:flex-end">
          <div style="background:#6366f1;height:6px;border-radius:3px;width:${{Math.round(parseFloat(pct)*.8)}}px"></div>
          ${{pct}}%
        </div>
      </td>
      <td style="text-align:right;color:${{v.cancelados ? 'var(--red)' : '#94a3b8'}}">${{v.cancelados}}</td>
      <td style="text-align:right;color:${{v.onHold ? 'var(--amber)' : '#94a3b8'}}">${{v.onHold}}</td>
    </tr>`;
  }}).join('');
}}

// Bookings = nº de reservas · PAX = soma de passageiros das reservas
let _heatModo = 'bookings';
function setHeatModo(m) {{
  _heatModo = m;
  ['bookings','pax'].forEach(v => {{ const b = document.getElementById('heat-modo-' + v); if (b) b.classList.toggle('active', v === m); }});
  renderHeatmap(currentFrom, currentTo);
}}

function renderHeatmap(from, to) {{
  const MONTHS_PT = ['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'];
  // Matriz montada das reservas CONFIRMED criadas no período selecionado
  const HEATMAP = {{}};
  let totalRes = 0;
  // Período todo no futuro (meses ✈): ainda não há reservas feitas nele → filtra pela data do voo
  const porVoo = !!from && from > HOJE;
  for (const b of BOOKINGS) {{
    if (b.s !== 'CONFIRMED' || !b.t) continue;
    const ref = porVoo ? b.t : b.d;
    if (from && (ref < from || ref > to)) continue;
    const cm = b.d.slice(0,7), tm = b.t.slice(0,7);
    const row = HEATMAP[cm] || (HEATMAP[cm] = {{}});
    const q = _heatModo === 'pax' ? (b.px || 0) : 1;
    row[tm] = (row[tm] || 0) + q;
    totalRes += q;
  }}
  const badge = document.getElementById('heatmap-badge');
  if (badge && from) badge.textContent = `${{porVoo ? 'voos' : 'reservas feitas'}} de ${{from.slice(8,10)}}/${{from.slice(5,7)}}/${{from.slice(2,4)}} a ${{to.slice(8,10)}}/${{to.slice(5,7)}}/${{to.slice(2,4)}} · ${{totalRes}} ${{_heatModo === 'pax' ? 'PAX' : 'reservas'}} · linhas = mês da reserva · colunas = mês do voo`;
  const allCreated = Object.keys(HEATMAP).sort();
  // Collect all tour months
  const tourSet = new Set();
  for (const row of Object.values(HEATMAP)) Object.keys(row).forEach(m => tourSet.add(m));
  const allTour = [...tourSet].sort();
  if (!allCreated.length) {{
    const el = document.getElementById('heatmap-container');
    if (el) el.innerHTML = '<div style="color:#94a3b8;font-size:.8rem;padding:12px">Nenhuma reserva confirmada no período</div>';
    return;
  }}

  // Max for color scale
  let maxVal = 0;
  for (const row of Object.values(HEATMAP))
    for (const v of Object.values(row)) if (v > maxVal) maxVal = v;

  const fmtYM = ym => {{
    const [y,m] = ym.split('-');
    return MONTHS_PT[parseInt(m)-1] + '/' + y.slice(2);
  }};
  const heatColor = v => {{
    if (!v) return 'background:#1e293b;color:#334155';
    const t = v / maxVal;
    const r = Math.round(30 + t * 79);
    const g = Math.round(41 + t * 60);
    const b = Math.round(99 + t * 156);
    const fg = t > 0.5 ? '#fff' : '#c4b5fd';
    return `background:rgb(${{r}},${{g}},${{b}});color:${{fg}};font-weight:${{t>0.3?'600':'400'}}`;
  }};

  let tbl = '<table style="border-collapse:separate;border-spacing:2px;font-size:.72rem;min-width:max-content">';
  // Header row
  tbl += '<thead><tr>';
  tbl += '<th style="padding:4px 10px;text-align:left;color:#94a3b8;font-weight:500">Reservou em ↓ Voou em →</th>';
  for (const tm of allTour) {{
    tbl += `<th style="padding:4px 8px;text-align:center;color:#94a3b8;font-weight:500;white-space:nowrap">${{fmtYM(tm)}}</th>`;
  }}
  tbl += '</tr></thead><tbody>';
  for (const cm of allCreated) {{
    tbl += `<tr><td style="padding:4px 10px;color:#94a3b8;white-space:nowrap;font-weight:500">${{fmtYM(cm)}}</td>`;
    for (const tm of allTour) {{
      const v = (HEATMAP[cm] || {{}})[tm] || 0;
      const tip = v ? `${{v}} ${{_heatModo === 'pax' ? 'PAX em reservas' : 'reserva' + (v>1?'s':'')}} feitas em ${{fmtYM(cm)}} para voos em ${{fmtYM(tm)}}` : '';
      tbl += `<td title="${{tip}}" style="padding:6px 8px;text-align:center;border-radius:4px;${{heatColor(v)}};min-width:44px;cursor:${{v?'default':''}}">${{v||''}}</td>`;
    }}
    tbl += '</tr>';
  }}
  tbl += '</tbody></table>';
  const el = document.getElementById('heatmap-container');
  if (el) el.innerHTML = tbl;
}}

// ─── Meta Orgânico ────────────────────────────────────────────────────────────
let _orgPosts = [];

function renderOrganico(from, to) {{
  if (!ORGANICO || !ORGANICO.length) return;
  const posts = ORGANICO.filter(p => p.criado_em >= from && p.criado_em <= to);
  const fb = posts.filter(p => p.plataforma === 'facebook');
  const ig = posts.filter(p => p.plataforma === 'instagram');

  // Stories são efêmeras (só as ativas agora) — tratadas separado dos posts permanentes
  const fbPosts   = fb.filter(p => p.tipo !== 'story');
  const igPosts   = ig.filter(p => p.tipo !== 'story');
  const fbStories = fb.filter(p => p.tipo === 'story');
  const igStories = ig.filter(p => p.tipo === 'story');

  const sum  = (arr, f) => arr.reduce((s, p) => s + (p[f] || 0), 0);
  const engFb = p => (p.curtidas||0) + (p.comentarios||0) + (p.compartilhamentos||0) + (p.engajados||0);
  const engIg = p => (p.curtidas||0) + (p.comentarios||0) + (p.salvos||0);

  setText('org-fb-posts',       fbPosts.length);
  setText('org-ig-posts',       igPosts.length);
  setText('org-fb-stories',     fbStories.length);
  setText('org-ig-stories',     igStories.length);
  setText('org-fb-curtidas',    fN(sum(fbPosts, 'curtidas')));
  setText('org-ig-curtidas',    fN(sum(igPosts, 'curtidas')));
  setText('org-fb-comentarios', fN(sum(fbPosts, 'comentarios')));
  setText('org-ig-comentarios', fN(sum(igPosts, 'comentarios')));
  setText('org-fb-eng',     fbPosts.length ? fN(Math.round(fbPosts.reduce((s,p)=>s+engFb(p),0)/fbPosts.length)) : '—');
  setText('org-ig-eng',     igPosts.length ? fN(Math.round(igPosts.reduce((s,p)=>s+engIg(p),0)/igPosts.length)) : '—');

  setText('org-eng-curtidas',         fN(sum(fbPosts, 'curtidas') + sum(igPosts, 'curtidas')));
  setText('org-eng-compartilhamentos', fN(sum(fbPosts, 'compartilhamentos') + sum(igPosts, 'salvos')));
  setText('org-eng-comentarios',      fN(sum(fbPosts, 'comentarios') + sum(igPosts, 'comentarios')));

  // Atualiza filtro de tipos
  const tipos = [...new Set(posts.map(p => p.tipo))].sort();
  const tipoSel = document.getElementById('org-filter-tipo');
  if (tipoSel) {{
    const prev = tipoSel.value;
    tipoSel.innerHTML = '<option value="">Todos os tipos</option>' +
      tipos.map(t => `<option value="${{t}}"${{t===prev?' selected':''}}>${{t}}</option>`).join('');
  }}

  _orgPosts = posts;
  renderOrganicoPosts();
  buildOrganicoCharts(fb, ig, posts);
}}

function renderOrganicoPosts() {{
  const plat = (document.getElementById('org-filter-plataforma')||{{}}).value || '';
  const tipo = (document.getElementById('org-filter-tipo')||{{}}).value || '';
  const sort = (document.getElementById('org-sort')||{{}}).value || 'curtidas';

  let posts = _orgPosts.filter(p =>
    (!plat || p.plataforma === plat) &&
    (!tipo || p.tipo === tipo)
  );
  posts = [...posts].sort((a, b) => {{
    if (sort === 'criado_em') return (b.criado_em > a.criado_em) ? 1 : -1;
    return (b[sort] || 0) - (a[sort] || 0);
  }});

  const tbody = document.getElementById('org-posts-body');
  if (!tbody) return;
  if (!posts.length) {{
    tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:#94a3b8;padding:24px">Nenhum post no período.</td></tr>';
    return;
  }}
  const engFb = p => (p.curtidas||0) + (p.comentarios||0) + (p.compartilhamentos||0) + (p.engajados||0);
  const engIg = p => (p.curtidas||0) + (p.comentarios||0) + (p.salvos||0);

  tbody.innerHTML = posts.map(p => {{
    const isFb      = p.plataforma === 'facebook';
    const platColor = isFb ? '#1877f2' : '#e1306c';
    const platLbl   = isFb ? 'FB' : 'IG';
    const salvComp  = isFb ? fN(p.compartilhamentos||0) : fN(p.salvos||0);
    const totalEng  = isFb ? engFb(p) : engIg(p);
    const msgEsc    = escHtml(p.mensagem||'—');
    const isStory   = p.tipo === 'story';
    return `<tr>
      <td><span class="badge" style="background:${{platColor}}22;color:${{platColor}};font-weight:700">${{platLbl}}</span></td>
      <td>${{isStory
        ? '<span class="badge" style="background:#f59e0b22;color:#f59e0b;font-weight:700">⏱ Story</span>'
        : `<span style="font-size:.75rem;color:#94a3b8;text-transform:capitalize">${{escHtml(p.tipo||'')}}</span>`}}</td>
      <td style="color:#94a3b8;white-space:nowrap">${{fDate(p.criado_em)}}</td>
      <td style="max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.8rem" title="${{msgEsc}}">${{msgEsc}}</td>
      <td style="text-align:right;color:#f59e0b">${{fN(p.curtidas||0)}}</td>
      <td style="text-align:right;color:#94a3b8">${{fN(p.comentarios||0)}}</td>
      <td style="text-align:right;color:#22c55e">${{salvComp}}</td>
      <td style="text-align:right;color:#06b6d4;font-weight:600">${{fN(totalEng)}}</td>
    </tr>`;
  }}).join('');
}}

function buildOrganicoCharts(fb, ig, posts) {{
  const engFb = p => (p.curtidas||0) + (p.comentarios||0) + (p.compartilhamentos||0) + (p.engajados||0);
  const engIg = p => (p.curtidas||0) + (p.comentarios||0) + (p.salvos||0);
  const avgArr = (arr, fn) => arr.length ? arr.reduce((s,p)=>s+fn(p),0)/arr.length : 0;

  // Gráfico 1 — Comparativo FB vs IG (médias)
  makeChart('chartOrgComparativo', {{
    type: 'bar',
    data: {{
      labels: ['Curtidas Médias', 'Comentários Médios', 'Eng. Médio'],
      datasets: [
        {{ label:'Facebook', backgroundColor:'rgba(24,119,242,.75)', borderRadius:4,
           data: [Math.round(avgArr(fb,p=>p.curtidas||0)), Math.round(avgArr(fb,p=>p.comentarios||0)), Math.round(avgArr(fb,engFb))] }},
        {{ label:'Instagram', backgroundColor:'rgba(225,48,108,.75)', borderRadius:4,
           data: [Math.round(avgArr(ig,p=>p.curtidas||0)), Math.round(avgArr(ig,p=>p.comentarios||0)), Math.round(avgArr(ig,engIg))] }},
      ]
    }},
    options:{{ responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}}},
      scales:{{x:{{grid:{{display:false}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true}}}} }}
  }});

  // Gráfico 2 — Posts por semana FB vs IG
  const timeMap = {{}};
  for (const p of posts) {{
    const dt = new Date(p.criado_em + 'T12:00:00');
    dt.setDate(dt.getDate() - dt.getDay());
    const key = dt.toISOString().slice(0,10);
    if (!timeMap[key]) timeMap[key] = {{fb:0, ig:0}};
    timeMap[key][p.plataforma==='instagram'?'ig':'fb']++;
  }}
  const tKeys = Object.keys(timeMap).sort();
  makeChart('chartOrgTimeline', {{
    type:'bar',
    data:{{ labels:tKeys.map(k=>k.slice(5)),
      datasets:[
        {{label:'Facebook',  data:tKeys.map(k=>timeMap[k].fb), backgroundColor:'rgba(24,119,242,.7)', borderRadius:3, stack:'s'}},
        {{label:'Instagram', data:tKeys.map(k=>timeMap[k].ig), backgroundColor:'rgba(225,48,108,.7)', borderRadius:3, stack:'s'}},
      ] }},
    options:{{ responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:14}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true,ticks:{{stepSize:1}}}}}} }}
  }});

  // Gráfico 3 — Engajamento médio por tipo de post
  const tipoMap = {{}};
  for (const p of posts) {{
    const t = p.tipo || 'outro';
    if (!tipoMap[t]) tipoMap[t] = {{total:0, count:0}};
    tipoMap[t].total += p.plataforma==='instagram' ? engIg(p) : engFb(p);
    tipoMap[t].count++;
  }}
  const tipoEntries = Object.entries(tipoMap).sort((a,b)=>(b[1].total/b[1].count)-(a[1].total/a[1].count));
  const COLORS = ['rgba(99,102,241,.75)','rgba(34,197,94,.75)','rgba(245,158,11,.75)','rgba(6,182,212,.75)','rgba(236,72,153,.75)'];
  makeChart('chartOrgTipos', {{
    type:'bar',
    data:{{ labels:tipoEntries.map(([t])=>t),
      datasets:[{{ label:'Eng. Médio',
        data:tipoEntries.map(([,v])=>Math.round(v.total/v.count)),
        backgroundColor:tipoEntries.map((_,i)=>COLORS[i%COLORS.length]), borderRadius:4 }}] }},
    options:{{ indexAxis:'y', responsive:true, plugins:{{legend:{{display:false}}}},
      scales:{{x:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true}},y:{{grid:{{display:false}}}}}} }}
  }});

  // Gráfico 4 — Curtidas semanais FB vs IG
  const alcMap = {{}};
  for (const p of posts) {{
    const dt = new Date(p.criado_em + 'T12:00:00');
    dt.setDate(dt.getDate() - dt.getDay());
    const key = dt.toISOString().slice(0,10);
    if (!alcMap[key]) alcMap[key] = {{fb:0, ig:0}};
    alcMap[key][p.plataforma==='instagram'?'ig':'fb'] += (p.curtidas||0);
  }}
  const aKeys = Object.keys(alcMap).sort();
  makeChart('chartOrgAlcance', {{
    type:'line',
    data:{{ labels:aKeys.map(k=>k.slice(5)),
      datasets:[
        {{label:'Facebook',  data:aKeys.map(k=>alcMap[k].fb), borderColor:'#1877f2', backgroundColor:'rgba(24,119,242,.1)', fill:true, tension:0.4, pointRadius:2}},
        {{label:'Instagram', data:aKeys.map(k=>alcMap[k].ig), borderColor:'#e1306c', backgroundColor:'rgba(225,48,108,.1)', fill:true, tension:0.4, pointRadius:2}},
      ] }},
    options:{{ responsive:true, interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{boxWidth:12}}}}}},
      scales:{{x:{{grid:{{display:false}},ticks:{{maxTicksLimit:14}}}},y:{{grid:{{color:'rgba(51,65,85,.4)'}},beginAtZero:true}}}} }}
  }});
}}

// ─── Init flatpickr ───────────────────────────────────────────────────────────
// ─── Card collapse ────────────────────────────────────────────────────────────
function toggleCard(bodyId, btnId) {{
  const body = document.getElementById(bodyId);
  const btn  = document.getElementById(btnId);
  if (!body) return;
  const hidden = body.style.display === 'none';
  body.style.display = hidden ? '' : 'none';
  if (btn) btn.textContent = hidden ? '▲ Minimizar' : '▼ Expandir';
}}

flatpickr.localize(flatpickr.l10ns.pt);
window.__vrFp = flatpickr("#date-range", {{
  mode: "range",
  dateFormat: "Y-m-d",
  altInput: true,
  altFormat: "d-m-Y",
  defaultDate: [D30_FROM, HOJE],
  minDate: D90_FROM,
  maxDate: MAX_VOO,
  showMonths: window.innerWidth > 760 ? 2 : 1,
  disableMobile: true,
  onChange: function(dates) {{
    if (dates.length === 2) {{
      ['range-preset','range-mes'].forEach(id => {{ const el = document.getElementById(id); if (el) el.value = ''; }});
      applyDateRange(_isoLocal(dates[0]), _isoLocal(dates[1]));
    }}
  }}
}});

// ─── Init com últimos 30d ─────────────────────────────────────────────────────
populateVendedorFilter();
popularMeses();
applyDateRange(D30_FROM, HOJE);
// renderHeatmap é chamado no refresh do período (segue o calendário)

// ─── Instagram init ───────────────────────────────────────────────────────────
function _fN2(v) {{
  if (v >= 1000000) return (v/1000000).toFixed(1)+'M';
  if (v >= 1000)    return (v/1000).toFixed(1)+'k';
  return String(v);
}}

// ─── Instagram Feed ────────────────────────────────────────────────────────────
let _igFilter   = 'todos';
let _igSort     = 'recentes';
let _igPage     = 1;
const _igPgSize = 24;

function _igTipo(m) {{
  const pt = ((m.media_product_type) || '').toUpperCase();
  if (pt === 'REELS' || pt === 'REEL') return 'REELS';
  return ((m.media_type) || 'IMAGE').toUpperCase();
}}

function initInstagram() {{
  const ig = IG_DATA;
  if (!ig || !ig.perfil) return;
  const p = ig.perfil;

  // Perfil
  document.getElementById('ig-username').textContent = '@' + (p.username || p.name || '—');
  document.getElementById('ig-bio').textContent = p.biography || '';
  document.getElementById('ig-followers').textContent   = _fN2(p.followers_count || 0);
  document.getElementById('ig-following').textContent   = _fN2(p.follows_count   || 0);
  document.getElementById('ig-media-count').textContent = _fN2(p.media_count     || 0);
  if (p.profile_picture_url) {{
    const img = document.getElementById('ig-avatar-img');
    img.src = p.profile_picture_url;
    img.style.display = 'block';
  }}

  // Botões de filtro por tipo
  const media = ig.media || [];
  const contagem = {{todos: media.length}};
  media.forEach(m => {{
    const t = _igTipo(m);
    contagem[t] = (contagem[t] || 0) + 1;
  }});
  const ordem  = ['todos','REELS','CAROUSEL_ALBUM','IMAGE','VIDEO'];
  const labels = {{todos:'Todos', REELS:'Reels', CAROUSEL_ALBUM:'Carrossel', IMAGE:'Imagem', VIDEO:'Vídeo'}};
  const filtersEl = document.getElementById('ig-type-filters');
  if (filtersEl) {{
    filtersEl.innerHTML = ordem.filter(k => contagem[k]).map(k =>
      `<button id="igf-${{k}}" onclick="igFiltrar('${{k}}')" style="padding:3px 10px;border-radius:20px;border:1px solid var(--border);background:${{k==='todos'?'var(--accent)':'var(--surface2)'}};color:${{k==='todos'?'#fff':'var(--text)'}};font-size:.72rem;cursor:pointer;white-space:nowrap">
        ${{labels[k]}} <span style="opacity:.65">${{contagem[k]}}</span>
      </button>`
    ).join('');
  }}

  igRenderFeed();
}}

function igFiltrar(tipo) {{
  _igFilter = tipo;
  _igPage   = 1;
  document.querySelectorAll('[id^="igf-"]').forEach(b => {{
    const active = b.id === 'igf-' + tipo;
    b.style.background = active ? 'var(--accent)' : 'var(--surface2)';
    b.style.color      = active ? '#fff'          : 'var(--text)';
  }});
  igRenderFeed();
}}

function igRenderFeed() {{
  _igSort = ((document.getElementById('ig-sort-sel') || {{}}).value) || 'recentes';
  const media = (IG_DATA.media || []);

  const filtrada = _igFilter === 'todos' ? media : media.filter(m => _igTipo(m) === _igFilter);

  const ordenada = [...filtrada].sort((a, b) => {{
    const ins = x => x.insights || {{}};
    if (_igSort === 'recentes')       return new Date(b.timestamp) - new Date(a.timestamp);
    if (_igSort === 'curtidas')       return (b.like_count||0) - (a.like_count||0);
    if (_igSort === 'salvos')         return (ins(b).saved||0) - (ins(a).saved||0);
    if (_igSort === 'compartilhados') return (ins(b).shares||0) - (ins(a).shares||0);
    if (_igSort === 'comentarios')    return (b.comments_count||0) - (a.comments_count||0);
    if (_igSort === 'alcance')        return (ins(b).reach||0) - (ins(a).reach||0);
    if (_igSort === 'impressoes')     return (ins(b).impressions||0) - (ins(a).impressions||0);
    return 0;
  }});

  // Mini KPIs
  const ins  = x => x.insights || {{}};
  const totL = filtrada.reduce((s,m) => s+(m.like_count||0), 0);
  const totC = filtrada.reduce((s,m) => s+(m.comments_count||0), 0);
  const totS = filtrada.reduce((s,m) => s+(ins(m).saved||0), 0);
  const totSh= filtrada.reduce((s,m) => s+(ins(m).shares||0), 0);
  const totR = filtrada.reduce((s,m) => s+(ins(m).reach||0), 0);
  const totI = filtrada.reduce((s,m) => s+(ins(m).impressions||0), 0);
  const totP = filtrada.reduce((s,m) => s+(ins(m).plays||0), 0);
  const avgE = filtrada.length ? Math.round((totL+totC+totS)/filtrada.length) : 0;
  const kEl  = document.getElementById('ig-mini-kpis');
  if (kEl) {{
    const K = (l,v,c) => `<div style="display:flex;flex-direction:column;gap:1px"><span style="font-size:.6rem;color:var(--sub);text-transform:uppercase;letter-spacing:.05em">${{l}}</span><span style="font-weight:700;font-size:.9rem;color:${{c||'var(--text)'}}">${{_fN2(v)}}</span></div>`;
    kEl.innerHTML =
      K('Posts', filtrada.length, '#e1306c') +
      K('Curtidas', totL) +
      K('Coments.', totC) +
      K('Salvos', totS, 'var(--cyan)') +
      K('Compart.', totSh, 'var(--green)') +
      (totR ? K('Alcance', totR, '#8a3ab9') : '') +
      (totI ? K('Impressões', totI) : '') +
      (totP ? K('Plays', totP, '#e6683c') : '') +
      K('Eng.Médio', avgE, 'var(--accent)');
  }}

  // Renderiza cards
  const pagina = ordenada.slice(0, _igPage * _igPgSize);
  const feed   = document.getElementById('ig-feed');
  if (!feed) return;
  feed.innerHTML = '';

  const badgeMap = {{
    REELS:          {{bg:'linear-gradient(135deg,#8a3ab9,#e95950)', label:'▶ Reel'}},
    CAROUSEL_ALBUM: {{bg:'linear-gradient(135deg,#405de6,#833ab4)', label:'⊞ Carrossel'}},
    VIDEO:          {{bg:'rgba(0,0,0,.75)',                         label:'▶ Vídeo'}},
  }};

  pagina.forEach(m => {{
    const tipo  = _igTipo(m);
    const thumb = m.thumbnail_url || m.media_url || '';
    const i     = m.insights || {{}};
    const saved   = i.saved       || 0;
    const shares  = i.shares      || 0;
    const plays   = i.plays       || 0;
    const reach   = i.reach       || 0;
    const impr    = i.impressions  || 0;
    const badge   = badgeMap[tipo];
    const dt      = (m.timestamp || '').slice(0, 10);

    const div = document.createElement('div');
    div.style.cssText = 'background:var(--surface2);border-radius:10px;overflow:hidden;cursor:pointer;transition:transform .15s;display:flex;flex-direction:column';
    div.onmouseenter = () => div.style.transform = 'translateY(-2px)';
    div.onmouseleave = () => div.style.transform = '';
    if (m.permalink) div.onclick = () => window.open(m.permalink, '_blank');
    div.title = (m.caption || '').slice(0, 140);

    div.innerHTML = `
      <div style="position:relative;aspect-ratio:1;overflow:hidden;background:#111;flex-shrink:0">
        ${{thumb ? `<img src="${{thumb}}" alt="" style="width:100%;height:100%;object-fit:cover" loading="lazy" onerror="this.parentNode.style.background='#222'">` : '<div style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;color:#555;font-size:2rem">📷</div>'}}
        ${{badge ? `<div style="position:absolute;top:6px;left:6px;background:${{badge.bg}};border-radius:5px;padding:2px 7px;font-size:.58rem;color:#fff;font-weight:700;letter-spacing:.02em">${{badge.label}}</div>` : ''}}
      </div>
      <div style="padding:8px 9px 8px;flex:1;display:flex;flex-direction:column;gap:4px">
        <div style="font-size:.6rem;color:var(--sub)">${{dt}}</div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:2px 6px;font-size:.7rem">
          <span title="Curtidas">♥ ${{_fN2(m.like_count||0)}}</span>
          <span title="Comentários">💬 ${{_fN2(m.comments_count||0)}}</span>
          <span title="Salvos" style="color:var(--cyan)">🔖 ${{saved ? _fN2(saved) : '—'}}</span>
          <span title="Compartilhamentos" style="color:var(--green)">↗ ${{shares ? _fN2(shares) : '—'}}</span>
          ${{reach ? `<span title="Alcance" style="color:#8a3ab9">👁 ${{_fN2(reach)}}</span>` : '<span></span>'}}
          ${{impr  ? `<span title="Impressões" style="color:var(--sub);font-size:.65rem">· ${{_fN2(impr)}} impr.</span>` : ''}}
          ${{plays ? `<span title="Plays" style="color:#e6683c;grid-column:span 2">▶ ${{_fN2(plays)}} plays</span>` : ''}}
        </div>
      </div>`;
    feed.appendChild(div);
  }});

  const lmw = document.getElementById('ig-load-more-wrap');
  if (lmw) lmw.style.display = ordenada.length > pagina.length ? 'block' : 'none';

  if (!pagina.length)
    feed.innerHTML = '<div style="color:var(--sub);padding:32px;text-align:center;grid-column:1/-1">Nenhum post encontrado neste filtro</div>';
}}

function igLoadMore() {{
  _igPage++;
  igRenderFeed();
}}
</script>

<!-- ═══════════════════════════ ANOTAÇÕES ════════════════════════════════ -->
<button id="vrAnnFab" onclick="vrToggleAnnPanel()" title="Anotações do dashboard"
  style="position:fixed;bottom:22px;right:22px;z-index:9998;background:var(--indigo);color:#fff;border:none;
         border-radius:999px;padding:12px 18px;font-size:.85rem;font-weight:600;box-shadow:0 8px 24px rgba(0,0,0,.4);
         cursor:pointer;display:flex;align-items:center;gap:6px">
  📌 Anotações<span id="vrAnnCount" style="background:rgba(255,255,255,.2);border-radius:999px;padding:1px 7px;font-size:.72rem"></span>
</button>

<div id="vrAnnPanel" style="display:none;position:fixed;bottom:78px;right:22px;z-index:9998;width:340px;max-height:70vh;
       background:var(--surface);border:1px solid var(--border);border-radius:14px;box-shadow:0 20px 50px rgba(0,0,0,.55);
       flex-direction:column;overflow:hidden">
  <div style="padding:14px 16px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center">
    <div style="font-weight:700;font-size:.9rem">📌 Anotações do dashboard</div>
    <button onclick="vrToggleAnnPanel()" style="background:none;border:none;color:var(--sub);cursor:pointer;font-size:1.1rem;line-height:1">✕</button>
  </div>

  <div id="vrAnnList" style="padding:10px 16px;overflow-y:auto;flex:1"></div>

  <div style="padding:12px 16px;border-top:1px solid var(--border);background:var(--surface2)">
    <div style="font-size:.7rem;color:var(--sub);text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px">Nova anotação</div>
    <input id="vrAnnDate" type="date" style="width:100%;background:var(--bg);border:1px solid var(--border);border-radius:8px;
           padding:7px 10px;color:var(--text);font-size:.82rem;margin-bottom:6px">
    <textarea id="vrAnnText" placeholder="Ex: Aumento no tarifário" rows="2" style="width:100%;background:var(--bg);
           border:1px solid var(--border);border-radius:8px;padding:7px 10px;color:var(--text);font-size:.82rem;
           resize:vertical;margin-bottom:8px"></textarea>
    <div style="display:flex;gap:6px">
      <button onclick="vrAddAnnotation()" class="tab-btn active" style="flex:1;font-size:.78rem;padding:7px">Salvar (só neste navegador)</button>
      <button onclick="vrCopyAnnotationMsg(event)" class="tab-btn" style="font-size:.78rem;padding:7px" title="Copia uma mensagem pra colar no chat do Claude e tornar permanente pra todo mundo">Copiar p/ Claude</button>
    </div>
    <div style="font-size:.68rem;color:var(--sub);margin-top:8px;line-height:1.4">
      Anotações salvas aqui aparecem como marcador nos gráficos diários da Rezdy, mas só neste navegador.
      Pra tornar permanente e visível pra todo mundo, use "Copiar p/ Claude" e cole a mensagem no chat.
    </div>
  </div>
</div>

<script>
function vrToggleAnnPanel() {{
  const panel = document.getElementById('vrAnnPanel');
  const opening = panel.style.display === 'none';
  panel.style.display = opening ? 'flex' : 'none';
  if (opening) vrRenderAnnList();
}}
function vrRenderAnnList() {{
  const listEl = document.getElementById('vrAnnCount');
  listEl.textContent = ANNOTATIONS_ALL.length || '';
  const wrap = document.getElementById('vrAnnList');
  if (!ANNOTATIONS_ALL.length) {{
    wrap.innerHTML = '<div style="color:var(--sub);font-size:.8rem;padding:12px 0;text-align:center">Nenhuma anotação ainda</div>';
    return;
  }}
  const sorted = [...ANNOTATIONS_ALL].sort((a,b) => b.date.localeCompare(a.date));
  wrap.innerHTML = sorted.map(a => {{
    const [y,m,d] = a.date.split('-');
    const badge = a.local
      ? '<span class="badge badge-blue">local</span>'
      : '<span class="badge badge-amber">salvo</span>';
    const delBtn = a.local
      ? `<button onclick="vrDeleteLocalAnnotation('${{a.date}}', this)" style="background:none;border:none;color:var(--red);cursor:pointer;font-size:.72rem;margin-left:6px">remover</button>`
      : '';
    return `<div style="padding:8px 0;border-bottom:1px solid rgba(51,65,85,.5)">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:2px">
        <span style="font-weight:600;font-size:.82rem">${{d}}/${{m}}/${{y}}</span>
        <span>${{badge}}${{delBtn}}</span>
      </div>
      <div style="font-size:.8rem;color:var(--text)">${{vrEscapeHtml(a.text)}}</div>
    </div>`;
  }}).join('');
}}
function vrAddAnnotation() {{
  const dateEl = document.getElementById('vrAnnDate');
  const textEl = document.getElementById('vrAnnText');
  const date = dateEl.value || new Date().toISOString().slice(0,10);
  const text = textEl.value.trim();
  if (!text) {{ textEl.focus(); return; }}
  const list = vrLoadLocalAnnotations();
  list.push({{ date, text }});
  vrSaveLocalAnnotations(list);
  textEl.value = '';
  vrRefreshAnnotatedCharts();
  vrRenderAnnList();
}}
function vrDeleteLocalAnnotation(date, btn) {{
  const list = vrLoadLocalAnnotations().filter(a => a.date !== date);
  vrSaveLocalAnnotations(list);
  vrRefreshAnnotatedCharts();
  vrRenderAnnList();
}}
function vrCopyAnnotationMsg(evt) {{
  const dateEl = document.getElementById('vrAnnDate');
  const textEl = document.getElementById('vrAnnText');
  const date = dateEl.value || new Date().toISOString().slice(0,10);
  const text = textEl.value.trim() || '(descreva a anotação aqui)';
  const [y,m,d] = date.split('-');
  const msg = `Anota no dashboard REPORTCLAUDE: dia ${{d}}/${{m}}/${{y}} — ${{text}}`;
  const btn = evt && evt.target;
  navigator.clipboard.writeText(msg).then(() => {{
    if (!btn) return;
    const original = btn.textContent;
    btn.textContent = 'Copiado!';
    setTimeout(() => {{ btn.textContent = original; }}, 1500);
  }}).catch(() => alert(msg));
}}
(function vrInitAnnDate(){{
  const dateEl = document.getElementById('vrAnnDate');
  if (dateEl) dateEl.value = new Date().toISOString().slice(0,10);
  const countEl = document.getElementById('vrAnnCount');
  if (countEl) countEl.textContent = ANNOTATIONS_ALL.length || '';
}})();
</script>
<style>
  .vr-card-tg {{ background:none; border:1px solid var(--border); color:var(--sub); border-radius:6px; width:22px; height:22px;
    font-size:.7rem; line-height:1; cursor:pointer; margin-right:8px; flex:none; vertical-align:middle; display:inline-flex;
    align-items:center; justify-content:center; padding:0 }}
  .vr-card-tg:hover {{ color:var(--text); border-color:var(--sub) }}
  .card.vr-min > :not(.vr-card-head) {{ display:none !important }}
  .card.vr-min > .vr-card-head {{ margin-bottom:0 !important }}
  .card.vr-min {{ padding-top:12px; padding-bottom:12px }}
</style>
<script>
// ─── Minimizar / expandir cards (estado salvo neste navegador) ──────────────
(function () {{
  const CHAVE = 'vr-cards-minimizados';
  let salvos;
  try {{ salvos = new Set(JSON.parse(localStorage.getItem(CHAVE) || '[]')); }} catch (e) {{ salvos = new Set(); }}
  const gravar = () => {{ try {{ localStorage.setItem(CHAVE, JSON.stringify([...salvos])); }} catch (e) {{}} }};
  const tituloDe = card => (card.querySelector('.vr-card-head')?.textContent || '').replace(/[▾▸]/g, '').trim().slice(0, 80);

  function aplicar(card, min) {{
    card.classList.toggle('vr-min', min);
    const b = card.querySelector(':scope > .vr-card-head .vr-card-tg');
    if (b) {{ b.textContent = min ? '▸' : '▾'; b.title = min ? 'Expandir card' : 'Minimizar card'; }}
  }}

  function preparar(card) {{
    if (card.dataset.vrMin) return;
    const head = card.firstElementChild;
    // Só cards com título + conteúdo (pula os KPIs pequenos)
    if (!head || card.children.length < 2 || head.classList.contains('kpi-label') || !head.textContent.trim()) return;
    card.dataset.vrMin = '1';
    head.classList.add('vr-card-head');
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'vr-card-tg';
    b.addEventListener('click', ev => {{
      ev.stopPropagation();
      const min = !card.classList.contains('vr-min');
      aplicar(card, min);
      const t = tituloDe(card); if (t) {{ min ? salvos.add(t) : salvos.delete(t); gravar(); }}
    }});
    // título em linha flex: botão entra antes do 1º item; senão, antes do texto
    const alvo = getComputedStyle(head).display.includes('flex') && head.firstElementChild ? head.firstElementChild : head;
    alvo.insertBefore(b, alvo.firstChild);
    aplicar(card, salvos.has(tituloDe(card)));
  }}

  // Aba Rezdy: um só controle por card (o ▾). Esconde os "▲ Minimizar" antigos e o ▼ dos
  // Vendedores, e reabre o que tiver ficado fechado por eles, para nada ficar preso.
  function unificarLegado() {{
    const tab = document.getElementById('tab-rezdy');
    if (!tab) return;
    tab.querySelectorAll('button[onclick^="toggleCard("]').forEach(b => {{
      if (b.dataset.vrLeg) return;
      b.dataset.vrLeg = '1';
      const m = /toggleCard\\('([^']+)'/.exec(b.getAttribute('onclick') || '');
      const corpo = m && document.getElementById(m[1]);
      if (corpo) corpo.style.display = '';
      b.style.display = 'none';
    }});
    const vp = document.getElementById('vend-perf');
    if (vp && !vp.dataset.vrLeg) {{
      vp.dataset.vrLeg = '1';
      const h = vp.querySelector(':scope > [onclick]');
      if (h) {{ h.removeAttribute('onclick'); h.style.cursor = ''; }}
      const seta = document.getElementById('vend-perf-seta');
      if (seta) seta.style.display = 'none';
      const corpo = document.getElementById('vend-perf-body');
      if (corpo) corpo.style.display = '';
      try {{ localStorage.removeItem('vendPerfFechado'); }} catch (e) {{}}
    }}
  }}

  const prepararTodos = () => {{ unificarLegado(); document.querySelectorAll('.card').forEach(preparar); }};

  window.vrMinimizarTodos = function (min) {{
    prepararTodos();
    document.querySelectorAll('.card[data-vr-min]').forEach(card => {{
      aplicar(card, min);
      const t = tituloDe(card); if (t) min ? salvos.add(t) : salvos.delete(t);
    }});
    gravar();
  }};

  // Cards criados depois (ex.: Comparação de Períodos) também ganham o botão
  let pend = null;
  new MutationObserver(() => {{ clearTimeout(pend); pend = setTimeout(prepararTodos, 150); }})
    .observe(document.body, {{ childList:true, subtree:true }});
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', prepararTodos);
  else prepararTodos();
}})();
</script>
<script src="comparacao.js?v={_versao_arquivo('comparacao.js')}"></script>
<script src="comparativo-mensal.js?v={_versao_arquivo('comparativo-mensal.js')}"></script>
</body>
</html>"""
    return html


# ─── Main ─────────────────────────────────────────────────────────────────────
def _extrair_meta_do_html():
    """Lê META_DATA, CAMPS_DIARIO e CRIATIVOS do index.html existente (fallback)."""
    import re
    try:
        with open(ARQUIVO_HTML, encoding="utf-8") as f:
            src = f.read()
        def _extract(var):
            m = re.search(rf'const {var}\s*=\s*(\{{.*?\}});', src, re.S)
            if not m:
                m = re.search(rf'const {var}\s*=\s*(\[.*?\]);', src, re.S)
            return json.loads(m.group(1)) if m else None
        meta       = _extract("META_DATA")
        camps_d    = _extract("CAMPS_DIARIO")
        criativos  = _extract("CRIATIVOS_PERIODOS")
        return meta, camps_d, criativos
    except Exception as e:
        print(f"       AVISO: não foi possível extrair Meta do HTML: {e}")
        return None, None, None


def _extrair_var_do_html(var):
    """Lê uma constante JSON (const VAR = ...;) do index.html publicado. None se não achar."""
    import re
    try:
        with open(ARQUIVO_HTML, encoding="utf-8") as f:
            src = f.read()
        m = re.search(rf'const {var}\s*=\s*', src)
        if not m:
            return None
        valor, _ = json.JSONDecoder().raw_decode(src[m.end():])
        return valor
    except Exception as e:
        print(f"       AVISO: não foi possível extrair {var} do HTML: {e}")
        return None


def main():
    import sys
    # Sem token Meta → trabalha só com a Rezdy (Meta, orgânico e Instagram vêm do HTML atual)
    rezdy_only = "--rezdy-only" in sys.argv or not META_TOKEN
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    print(f"\n=== Vertical Rio Dashboard — {agora} ===\n")

    cupom_meta = {}
    if rezdy_only:
        print("[META ] Modo --rezdy-only: reutilizando dados Meta do HTML atual...")
        meta, camps_diario, criativos = _extrair_meta_do_html()
        if not meta:
            print("       ERRO: não encontrou META_DATA no HTML. Rode sem --rezdy-only.")
            sys.exit(1)
        print(f"       Meta carregado do HTML existente.")
    else:
        try:
            print("[ 1/8 ] Meta Ads — resumo 30d (API)...")
            d30 = buscar_meta_periodo("last_30d")
            print(f"       Gasto R${d30['gasto']:,.2f} | CTR {d30['ctr']}% | Conv.Inic. {d30['conversas']}")

            print("[ 2/8 ] Meta Ads — campanhas 30d...")
            campanhas = buscar_meta_campanhas("last_30d")
            print(f"       {len(campanhas)} campanhas")

            # histórico diário desde 01/01/2025 (mesmo início dos bookings do Rezdy) para as visões semanal/mensal
            _dias_hist = (datetime.now().date() - datetime(2025, 1, 1).date()).days + 1
            print(f"[ 3/8 ] Meta Ads — diario conta {_dias_hist}d (desde 01/01/2025)...")
            diario = buscar_meta_diario(_dias_hist)
            print(f"       {len(diario)} dias")

            print("[ 4/8 ] Meta Ads — diário por campanha 90d...")
            camps_diario = buscar_meta_diario_campanhas(90)
            print(f"       {len(camps_diario)} campanhas × 90d")

            print("[ 5/8 ] Meta Ads — criativos 4 períodos (7d/14d/30d/90d)...")
            criativos_d7  = buscar_meta_criativos("last_7d")
            criativos_d14 = buscar_meta_criativos("last_14d")
            criativos_d30 = buscar_meta_criativos("last_30d")
            criativos_d90 = buscar_meta_criativos("last_90d")
            criativos = {"d7": criativos_d7, "d14": criativos_d14, "d30": criativos_d30, "d90": criativos_d90}
            print(f"       {len(criativos_d30)} criativos ativos (30d)")
            try:
                links = buscar_links_anuncios({a["id"] for lista in criativos.values() for a in lista})
                for lista in criativos.values():
                    for a in lista:
                        a["link"] = links.get(a["id"])
                print(f"       Links de destino: {len(links)} anúncios")
            except Exception as e:
                print(f"       AVISO links de destino: {e}")

            cupom_meta = buscar_meta_adsets_cupom("last_30d")
            print(f"       Cupons Meta: carioquinha R${cupom_meta.get('CARIOQUINHA',0):,.2f} | voabrasil R${cupom_meta.get('VOABRASIL',0):,.2f}")

            meta = {"d30": d30, "campanhas": campanhas, "diario": diario}
        except Exception as e_meta:
            # Falha na API Meta (ex.: token expirado) não pode travar a atualização do Rezdy:
            # reaproveita os dados Meta já publicados no index.html.
            print(f"       AVISO Meta Ads indisponível ({type(e_meta).__name__}: {e_meta})")
            print("       Reutilizando dados Meta do HTML atual; Rezdy segue atualizado.")
            meta, camps_diario, criativos = _extrair_meta_do_html()
            cupom_meta = {}
            if not meta:
                print("       ERRO: sem META_DATA no HTML para fallback.")
                sys.exit(1)

    organico_fb, organico_ig, ig_dados = [], [], {}
    _page_token_ig, _ig_id = META_TOKEN, IG_ACCOUNT_ID
    if rezdy_only:
        print("[ 6-7 ] Orgânico + Instagram: pulado (--rezdy-only), reutilizando do HTML atual.")
    else:
      print("[ 6/8 ] Meta Orgânico + Instagram — descobrindo páginas e posts...")
      try:
          paginas = buscar_paginas()
          if not paginas:
              print("       Nenhuma página retornada — dados orgânicos não disponíveis.")
          else:
              page       = paginas[0]
              page_id    = page["id"]
              page_token = page.get("access_token", META_TOKEN)
              ig_info    = page.get("instagram_business_account") or {}
              ig_id_page = ig_info.get("id", "")
              print(f"       Página: {page.get('name','?')} (id={page_id})")
              if ig_id_page:
                  _page_token_ig = page_token
                  _ig_id         = ig_id_page
              try:
                  organico_fb = buscar_organico_facebook(page_id, page_token, 90)
                  print(f"       {len(organico_fb)} posts Facebook")
              except Exception as e_fb:
                  print(f"       AVISO Facebook orgânico: {e_fb}")
              stories_fb = buscar_stories_facebook(page_id, page_token)
              if stories_fb:
                  print(f"       {len(stories_fb)} stories Facebook ativas")
                  organico_fb += stories_fb
              if ig_id_page:
                  try:
                      organico_ig = buscar_organico_instagram(ig_id_page, 90)
                      print(f"       {len(organico_ig)} posts Instagram (orgânico)")
                  except Exception as e_ig:
                      print(f"       AVISO Instagram orgânico: {type(e_ig).__name__}")
                  stories_ig = buscar_stories_instagram(ig_id_page)
                  if stories_ig:
                      print(f"       {len(stories_ig)} stories Instagram ativas")
                      organico_ig += stories_ig
              else:
                  print("       Instagram Business Account não encontrado na página.")
      except Exception as e:
          print(f"       AVISO geral orgânico: {e}")

      print("[ 7/8 ] Instagram — perfil e posts (page token)...")
      try:
          ig_dados = buscar_instagram_dados(_ig_id, page_token=_page_token_ig, dias=180)
          n_posts  = len(ig_dados.get("media", []))
          seg      = ig_dados.get("perfil", {}).get("followers_count", 0)
          username = ig_dados.get("perfil", {}).get("username", "?")
          print(f"       @{username} | {seg:,} seguidores | {n_posts} posts")
      except Exception as e:
          print(f"       AVISO Instagram: {e}")

    # Se o token Meta falhou, não apaga o orgânico/Instagram já publicados
    if not organico_fb and not organico_ig:
        _org_ant = _extrair_var_do_html("ORGANICO")
        if _org_ant:
            organico_fb = _org_ant
            print(f"       Orgânico indisponível — reutilizando {len(_org_ant)} posts do HTML atual.")
    if not (ig_dados or {}).get("media"):
        _ig_ant = _extrair_var_do_html("IG_DATA")
        if _ig_ant:
            ig_dados = _ig_ant
            print("       Instagram indisponível — reutilizando dados do HTML atual.")

    print(f"[ 8/8 ] Rezdy — reservas desde {REZDY_DESDE}...")
    reservas = buscar_rezdy_reservas()
    print(f"       {len(reservas)} reservas")

    print("[ 9/9 ] Processando e gerando HTML...")
    rezdy_dados = processar_rezdy(reservas)
    data_min = rezdy_dados["por_dia"][0]["data"] if rezdy_dados["por_dia"] else "?"
    print(f"       {data_min} a hoje: {rezdy_dados['confirmadas']} conf | R${rezdy_dados['receita']:,.2f} | {len(rezdy_dados['todos_bookings'])} bookings")

    html = gerar_html(meta, rezdy_dados, camps_diario, criativos, agora, organico_fb, organico_ig, cupom_meta, ig_dados)

    with open(ARQUIVO_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"\nOK: {ARQUIVO_HTML} gerado ({len(html):,} chars)")


if __name__ == "__main__":
    main()
