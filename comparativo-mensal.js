/*
 * comparativo-mensal.js — aba "Comparativo Mensal" do Dashboard Vertical Rio
 *
 * Três meses lado a lado (mais o mesmo mês do ano anterior), em mês calendário ou ciclo 26→25.
 * Fontes, todas já publicadas com o dashboard:
 *   META_DATA.diario   — Meta Ads por dia desde 01/2025 (conta toda)
 *   CAMPS_DIARIO       — Meta Ads por campanha e dia (últimos 90 dias)
 *   data/comparacao.json — Rezdy (reservas, pagamentos, itens) desde 01/2025
 *   data/google_ads.json — Google Ads por mês e campanha (coleta manual, ver "fonte" no arquivo)
 *   data/criativos_top.json — criativos com melhor desempenho, com thumbnail e link do Instagram
 * Nada é estimado: período em andamento usa só os dias transcorridos e é sinalizado.
 */
(() => {
  const ROOT_ID = 'cmpm-root';
  const MESES = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];
  const GW = {STRIPE: 'Stripe', PAYPAL: 'PayPal', REDE: 'Rede', GYG: 'GetYourGuide', PIX: 'Pix', CASH: 'Dinheiro', CARTAO: 'Cartão', OTHER: 'Outros'};
  const NAO_RECEBIDO = ['FREE', 'PROMO_CODE', 'REFUND'];
  const S = {modo: 'mes', fim: null, rez: null, google: null, cri: null, carregando: null, chart: null};
  try { S.modo = localStorage.getItem('vr_cmpm_modo') || 'mes'; } catch (_) {}

  // ─── utilidades ────────────────────────────────────────────────────────────
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const pad = n => String(n).padStart(2, '0');
  const hoje = () => (typeof HOJE === 'string' ? HOJE : new Date().toISOString().slice(0, 10));
  const nf = (v, d = 0) => v == null || !isFinite(v) ? '—' : v.toLocaleString('pt-BR', {minimumFractionDigits: d, maximumFractionDigits: d});
  const brl = (v, d = 0) => v == null || !isFinite(v) ? '—' : 'R$ ' + nf(v, d);
  const pctv = v => v == null || !isFinite(v) ? '—' : nf(v, 2) + '%';
  const div = (a, b) => (b ? a / b : null);
  const mk = (y, m) => { while (m < 1) { m += 12; y--; } while (m > 12) { m -= 12; y++; } return `${y}-${pad(m)}`; };
  const desloca = (k, n) => mk(+k.slice(0, 4), +k.slice(5, 7) + n);
  const nomeMes = k => `${MESES[+k.slice(5, 7) - 1]}/${k.slice(2, 4)}`;
  const ultimoDia = k => { const [y, m] = k.split('-').map(Number); return `${k}-${pad(new Date(y, m, 0).getDate())}`; };
  function intervalo(k) {
    if (S.modo === 'ciclo') { const ant = desloca(k, -1); return {ini: `${ant}-26`, fim: `${k}-25`}; }
    return {ini: `${k}-01`, fim: ultimoDia(k)};
  }
  const efetivo = r => ({...r, fimEf: r.fim < hoje() ? r.fim : hoje(), andamento: r.fim > hoje()});
  const dentro = (d, r) => d >= r.ini && d <= r.fimEf;

  function delta(a, b, inverso) {
    if (a == null || b == null || !isFinite(a) || !isFinite(b) || b === 0) return '<span class="cmpm-mut">—</span>';
    const p = (a / b - 1) * 100, bom = inverso ? p <= 0 : p >= 0;
    return `<span style="color:${Math.abs(p) < 0.5 ? 'var(--sub)' : bom ? 'var(--green)' : 'var(--red)'}">${p >= 0 ? '+' : ''}${nf(p, 1)}%</span>`;
  }

  // ─── carga dos arquivos ────────────────────────────────────────────────────
  function carregar() {
    const v = hoje();
    const get = (u, padrao) => fetch(`${u}?v=${v}`, {cache: 'no-cache'}).then(r => r.ok ? r.json() : padrao).catch(() => padrao);
    S.carregando ||= Promise.all([get('data/comparacao.json', null), get('data/google_ads.json', null), get('data/criativos_top.json', null)])
      .then(([rez, google, cri]) => { S.rez = rez; S.google = google; S.cri = cri; });
    return S.carregando;
  }

  // ─── agregações ────────────────────────────────────────────────────────────
  function meta(r) {
    const o = {g: 0, i: 0, c: 0, cv: 0, dias: 0};
    (typeof META_DATA !== 'undefined' && META_DATA.diario || []).forEach(x => {
      if (dentro(x.data, r)) { o.g += x.gasto || 0; o.i += x.impressoes || 0; o.c += x.cliques || 0; o.cv += x.conversas || 0; o.dias++; }
    });
    return o.dias ? o : null;
  }
  function google(k) {
    if (S.modo !== 'mes' || !S.google || !S.google.meses[k]) return null;
    const o = {g: 0, i: 0, c: 0, cv: 0};
    S.google.meses[k].campanhas.forEach(([, g, i, c, cv]) => { o.g += g; o.i += i; o.c += c; o.cv += cv; });
    return o;
  }
  function rezdy(r) {
    if (!S.rez) return null;
    const o = {bk: 0, pax: 0, bruto: 0, rec: 0, foc: 0, promo: 0, refund: 0, ex: 0, ab: 0, canc: 0, on: 0, int: 0, neg: 0, voos: 0, paxVoo: 0, gw: {}};
    S.rez.b.forEach(b => {
      const [, d, s, c, v, , pag, itens] = b;
      if (s === 'C' && itens) itens.forEach(it => { if (dentro(it[1] || '', r)) { o.voos++; o.paxVoo += it[3] || 0; } });
      if (!dentro(d, r)) return;
      if (s === 'A') { o.ab++; return; }
      if (s === 'X') { o.canc++; return; }
      if (s !== 'C') return;
      o.bk++; o.bruto += v || 0;
      if (c === 'O') o.on++; else if (c === 'I') o.int++; else if (c === 'N') o.neg++;
      Object.entries(pag || {}).forEach(([g, val]) => {
        if (g === 'FREE') o.foc += val; else if (g === 'PROMO_CODE') o.promo += val; else if (g === 'REFUND') o.refund += val;
        else { o.rec += val; o.gw[g] = (o.gw[g] || 0) + val; }
      });
      (itens || []).forEach(it => { o.pax += it[3] || 0; (it[4] || []).forEach(e => { o.ex += e[2] || 0; }); });
    });
    return o;
  }

  // Campanhas Meta por mês (CAMPS_DIARIO cobre ~90 dias)
  function campanhasMeta(meses, rs) {
    const lista = typeof CAMPS_DIARIO !== 'undefined' ? CAMPS_DIARIO : [];
    const inicioDados = lista.reduce((m, c) => Object.keys(c.daily).reduce((a, d) => d < a ? d : a, m), '9999');
    return {inicioDados, linhas: lista.map(c => ({nome: c.nome, meses: meses.map((k, i) => {
      const o = {g: 0, i: 0, c: 0, m: 0, dias: 0};
      Object.entries(c.daily).forEach(([d, v]) => { if (dentro(d, rs[i])) { o.g += v.g; o.i += v.i; o.c += v.c; o.m += v.m; o.dias++; } });
      return o.dias ? o : null;
    })})).filter(l => l.meses.some(Boolean)).sort((a, b) => (b.meses.reduce((s, x) => s + (x ? x.g : 0), 0)) - (a.meses.reduce((s, x) => s + (x ? x.g : 0), 0)))};
  }

  // Aumentos de orçamento Meta: semana com gasto médio/dia ≥ +25% (e ≥ R$ 20/dia a mais) que a anterior
  function aumentosMeta(r) {
    const lista = typeof CAMPS_DIARIO !== 'undefined' ? CAMPS_DIARIO : [];
    const seg = d => { const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x.toISOString().slice(0, 10); };
    const ev = [];
    lista.forEach(c => {
      const sem = {};
      Object.entries(c.daily).forEach(([d, v]) => { const w = seg(d); const s = sem[w] ||= {g: 0, c: 0, m: 0, dias: 0}; s.g += v.g; s.c += v.c; s.m += v.m; s.dias++; });
      const ws = Object.keys(sem).sort();
      for (let i = 1; i < ws.length; i++) {
        const a = sem[ws[i - 1]], b = sem[ws[i]];
        if (a.dias < 3 || b.dias < 3 || ws[i] < r.ini || ws[i] > r.fimEf) continue;
        const ga = a.g / a.dias, gb = b.g / b.dias;
        if (gb >= ga * 1.25 && gb - ga >= 20) ev.push({nome: c.nome, semana: ws[i], ga, gb, a, b});
      }
    });
    return ev.sort((x, y) => x.semana < y.semana ? -1 : 1);
  }

  // Correlação investimento Meta × bookings (semanas completas, últimas 52) e semanas de aumento
  function correlacao(fimRef) {
    if (!S.rez || typeof META_DATA === 'undefined') return null;
    const seg = d => { const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x.toISOString().slice(0, 10); };
    const g = {}, bk = {}, on = {};
    META_DATA.diario.forEach(x => { const w = seg(x.data); g[w] = (g[w] || 0) + (x.gasto || 0); });
    S.rez.b.forEach(b => { if (b[2] !== 'C') return; const w = seg(b[1]); bk[w] = (bk[w] || 0) + 1; if (b[3] === 'O') on[w] = (on[w] || 0) + 1; });
    const limite = seg(fimRef < hoje() ? fimRef : hoje());
    const primeira = seg(META_DATA.diario[0].data);
    const ws = Object.keys(g).filter(w => w > primeira && w < limite).sort().slice(-52);
    if (ws.length < 8) return null;
    const pear = (x, y) => { const n = x.length, mx = x.reduce((a, b) => a + b, 0) / n, my = y.reduce((a, b) => a + b, 0) / n; let sxy = 0, sx = 0, sy = 0; x.forEach((a, i) => { sxy += (a - mx) * (y[i] - my); sx += (a - mx) ** 2; sy += (y[i] - my) ** 2; }); return sx && sy ? sxy / Math.sqrt(sx * sy) : null; };
    const lag = (ser, l) => pear(ws.slice(0, ws.length - l).map(w => g[w]), ws.slice(l).map(w => ser[w] || 0));
    const aum = [];
    for (let i = 1; i < ws.length; i++) {
      const a = g[ws[i - 1]], b = g[ws[i]];
      if (b >= a * 1.25 && b - a >= 500) aum.push({w: ws[i], a, b, bkA: bk[ws[i - 1]] || 0, bkB: bk[ws[i]] || 0, bkN: i + 1 < ws.length ? bk[ws[i + 1]] || 0 : null, onA: on[ws[i - 1]] || 0, onB: on[ws[i]] || 0});
    }
    const subiu = aum.filter(e => e.bkB > e.bkA).length;
    return {n: ws.length, ini: ws[0], fim: ws[ws.length - 1], r: [0, 1, 2].map(l => lag(bk, l)), ron: [0, 1, 2].map(l => lag(on, l)), aum, subiu};
  }
  const forca = r => r == null ? '—' : Math.abs(r) < 0.2 ? 'nenhuma' : Math.abs(r) < 0.4 ? (r > 0 ? 'fraca positiva' : 'fraca negativa') : Math.abs(r) < 0.7 ? (r > 0 ? 'moderada positiva' : 'moderada negativa') : (r > 0 ? 'forte positiva' : 'forte negativa');

  // ─── renderização ──────────────────────────────────────────────────────────
  function mesesDisponiveis() {
    const ini = '2025-01', fim = hoje().slice(0, 7), out = [];
    for (let k = fim; k >= ini; k = desloca(k, -1)) out.push(k);
    return out;
  }
  const linha = (rot, vals, fmt, opt = {}) => {
    const [m2, m1, m0, yy] = vals;
    return `<tr${opt.destaque ? ' class="cmpm-hl"' : ''}><td>${rot}${opt.nota ? ` <span class="cmpm-mut" title="${esc(opt.nota)}">ⓘ</span>` : ''}</td><td>${fmt(m2)}</td><td>${fmt(m1)}</td><td class="cmpm-b">${fmt(m0)}</td><td>${delta(m0, m1, opt.inv)}</td><td>${fmt(yy)}</td><td>${delta(m0, yy, opt.inv)}</td></tr>`;
  };

  function render() {
    const root = document.getElementById(ROOT_ID);
    if (!root) return;
    const lista = mesesDisponiveis();
    if (!S.fim) S.fim = lista[0];
    const k0 = S.fim, ks = [desloca(k0, -2), desloca(k0, -1), k0, desloca(k0, -12)];
    const rs = ks.map(k => efetivo(intervalo(k)));
    const M = rs.map(meta), G = ks.map(google), R = rs.map(rezdy);
    const midia = ks.map((_, i) => (M[i] || G[i]) ? (M[i] ? M[i].g : 0) + (G[i] ? G[i].g : 0) : null);
    const rot = ks.map((k, i) => `${S.modo === 'ciclo' ? 'Ciclo ' : ''}${nomeMes(k)}${rs[i].andamento ? '*' : ''}`);
    const f = (arr, fn) => arr.map(x => x ? fn(x) : null);
    const ab = R.map(x => x ? x.ab : null);
    const abSuspeito = ab[2] != null && ab[3] && ab[2] < ab[3] * 0.3;

    const cab = `<thead><tr><th>Métrica</th><th>${rot[0]}</th><th>${rot[1]}</th><th>${rot[2]}</th><th>vs mês ant.</th><th>${rot[3]}</th><th>vs ano ant.</th></tr></thead>`;
    const tMidia = `<table class="cmpm-tb">${cab}<tbody>
      <tr class="cmpm-sec"><td colspan="7">Meta Ads</td></tr>
      ${linha('Investimento', f(M, x => x.g), v => brl(v), {inv: false})}
      ${linha('Impressões', f(M, x => x.i), v => nf(v))}
      ${linha('Cliques', f(M, x => x.c), v => nf(v))}
      ${linha('CTR', f(M, x => div(x.c, x.i) * 100), pctv)}
      ${linha('CPC', f(M, x => div(x.g, x.c)), v => brl(v, 2), {inv: true})}
      ${linha('CPM', f(M, x => div(x.g, x.i) * 1000), v => brl(v, 2), {inv: true})}
      ${linha('Conversas iniciadas', f(M, x => x.cv), v => nf(v))}
      ${linha('Custo por conversa', f(M, x => div(x.g, x.cv)), v => brl(v, 2), {inv: true})}
      <tr class="cmpm-sec"><td colspan="7">Google Ads ${S.modo === 'ciclo' ? '<span class="cmpm-mut">(só em mês calendário)</span>' : ''}</td></tr>
      ${linha('Investimento', f(G, x => x.g), v => brl(v))}
      ${linha('Cliques', f(G, x => x.c), v => nf(v))}
      ${linha('CPC médio', f(G, x => div(x.g, x.c)), v => brl(v, 2), {inv: true})}
      ${linha('Conversões do painel', f(G, x => x.cv), v => nf(v), {nota: '≈98% são initiate_checkout do GA4, não compras'})}
      <tr class="cmpm-sec"><td colspan="7">Mídia paga × reservas</td></tr>
      ${linha(S.modo === 'ciclo' ? 'Mídia total (só Meta no ciclo)' : 'Mídia total (Meta + Google)', midia, v => brl(v), {destaque: true})}
      ${linha(S.modo === 'ciclo' ? 'Meta por booking' : 'Mídia por booking', midia.map((v, i) => R[i] && v != null ? div(v, R[i].bk) : null), v => brl(v, 2), {inv: true, destaque: true})}
      ${linha('Receita recebida por R$ 1 de mídia', midia.map((v, i) => R[i] && v ? div(R[i].rec, v) : null), v => v == null ? '—' : nf(v, 1) + '×')}
    </tbody></table>`;

    const tRez = `<table class="cmpm-tb">${cab}<tbody>
      ${linha('Bookings confirmados', f(R, x => x.bk), v => nf(v), {destaque: true})}
      ${linha('PAX', f(R, x => x.pax), v => nf(v))}
      ${linha('Receita bruta', f(R, x => x.bruto), v => brl(v))}
      ${linha('Recebido (sem cortesia, cupom e estorno)', f(R, x => x.rec), v => brl(v), {destaque: true})}
      ${linha('Ticket médio (bruto)', f(R, x => div(x.bruto, x.bk)), v => brl(v))}
      ${linha('Cortesias (FOC)', f(R, x => x.foc), v => brl(v), {inv: true})}
      ${linha('Cupons', f(R, x => x.promo), v => brl(v), {inv: true})}
      ${linha('Estornos', f(R, x => x.refund), v => brl(v), {inv: true})}
      ${linha('Receita de extras', f(R, x => x.ex), v => brl(v))}
      ${linha('Canal online (site)', f(R, x => x.on), v => nf(v))}
      ${linha('Canal interno', f(R, x => x.int), v => nf(v))}
      ${linha('Negotiated Rate (GYG)', f(R, x => x.neg), v => nf(v))}
      ${linha('Cancelados', f(R, x => x.canc), v => nf(v), {inv: true})}
      ${linha('Carrinhos abandonados', ab, v => nf(v), {inv: true, nota: 'Desde set/26 a captura de abandonos caiu (~400/mês em 2025 → 24–41): não comparar com 2025'})}
      ${linha('Voos realizados (data do voo)', f(R, x => x.voos), v => nf(v))}
      ${linha('PAX voados', f(R, x => x.paxVoo), v => nf(v))}
    </tbody></table>`;

    // Gateways
    const gws = [...new Set(R.slice(0, 3).flatMap(x => x ? Object.keys(x.gw) : []))].sort((a, b) => (R[2]?.gw[b] || 0) - (R[2]?.gw[a] || 0));
    const tGw = `<table class="cmpm-tb"><thead><tr><th>Gateway</th>${rot.slice(0, 3).map(r => `<th>${r}</th>`).join('')}<th>% em ${rot[2]}</th><th>vs mês ant.</th></tr></thead><tbody>${gws.map(g => {
      const v = R.slice(0, 3).map(x => x ? x.gw[g] || 0 : null);
      return `<tr><td>${esc(GW[g] || g)}</td>${v.map((x, i) => `<td${i === 2 ? ' class="cmpm-b"' : ''}>${brl(x)}</td>`).join('')}<td>${R[2] ? pctv(div(v[2], R[2].rec) * 100) : '—'}</td><td>${delta(v[2], v[1])}</td></tr>`;
    }).join('')}</tbody></table>`;

    // Campanhas Meta
    const cm = campanhasMeta(ks.slice(0, 3), rs.slice(0, 3));
    const parcial = cm.inicioDados > rs[0].ini;
    const tCamp = `<table class="cmpm-tb"><thead><tr><th>Campanha Meta</th>${rot.slice(0, 3).map(r => `<th colspan="3">${r}</th>`).join('')}</tr><tr><th></th>${rot.slice(0, 3).map(() => '<th>Gasto</th><th>CPC</th><th>Conv.</th>').join('')}</tr></thead><tbody>${cm.linhas.map(l => `<tr${/MENSAGEM/i.test(l.nome) ? ' class="cmpm-hl"' : ''}><td class="cmpm-nm">${esc(l.nome)}</td>${l.meses.map(x => x ? `<td>${brl(x.g)}</td><td>${brl(div(x.g, x.c), 2)}</td><td>${nf(x.m)}${x.m ? `<span class="cmpm-mut"> · ${brl(x.g / x.m)}</span>` : ''}</td>` : '<td class="cmpm-mut">—</td><td></td><td></td>').join('')}</tr>`).join('')}</tbody></table>`;

    // Aumentos de orçamento
    const rJan = {ini: rs[0].ini, fimEf: rs[2].fimEf};
    const evM = aumentosMeta(rJan);
    const br = d => `${d.slice(8, 10)}/${d.slice(5, 7)}`;
    const tAumM = evM.length ? `<table class="cmpm-tb"><thead><tr><th>Semana de</th><th>Campanha</th><th>Gasto/dia</th><th>Cliques/dia</th><th>CPC</th><th>Conversas</th><th>Custo/conversa</th></tr></thead><tbody>${evM.map(e => `<tr><td>${br(e.semana)}</td><td class="cmpm-nm">${esc(e.nome)}</td><td>${brl(e.ga)} → <b>${brl(e.gb)}</b> ${delta(e.gb, e.ga)}</td><td>${nf(e.a.c / e.a.dias)} → ${nf(e.b.c / e.b.dias)}</td><td>${brl(div(e.a.g, e.a.c), 2)} → ${brl(div(e.b.g, e.b.c), 2)}</td><td>${nf(e.a.m)} → ${nf(e.b.m)}</td><td>${brl(div(e.a.g, e.a.m))} → ${brl(div(e.b.g, e.b.m))}</td></tr>`).join('')}</tbody></table>` : '<p class="cmpm-mut">Nenhum salto de gasto ≥ 25% semana a semana no período.</p>';
    const evG = (S.google?.orcamento || []).filter(([d]) => d >= rs[0].ini && d <= rs[2].fimEf);
    const tAumG = evG.length ? `<table class="cmpm-tb"><thead><tr><th>Data</th><th>Campanha Google</th><th>Orçamento/dia</th></tr></thead><tbody>${evG.map(([d, c, a, b]) => `<tr><td>${br(d)}</td><td class="cmpm-nm">${esc(c)}</td><td>${brl(a, 2)} → <b>${brl(b, 2)}</b> ${delta(b, a)}</td></tr>`).join('')}</tbody></table><p class="cmpm-mut" style="margin-top:6px">${esc(S.google.orcamento_nota || '')}</p>` : '<p class="cmpm-mut">Sem alterações de orçamento do Google registradas para esses meses.</p>';

    // Google por campanha
    const gc = {};
    ks.slice(0, 3).forEach((k, i) => (S.modo === 'mes' && S.google?.meses[k]?.campanhas || []).forEach(([n, g, im, c, cv]) => { (gc[n] ||= [null, null, null])[i] = {g, im, c, cv}; }));
    const tGC = Object.keys(gc).length ? `<table class="cmpm-tb"><thead><tr><th>Campanha Google</th>${rot.slice(0, 3).map(r => `<th colspan="3">${r}</th>`).join('')}</tr><tr><th></th>${rot.slice(0, 3).map(() => '<th>Custo</th><th>Cliques</th><th>CPC</th>').join('')}</tr></thead><tbody>${Object.entries(gc).sort((a, b) => b[1].reduce((s, x) => s + (x ? x.g : 0), 0) - a[1].reduce((s, x) => s + (x ? x.g : 0), 0)).map(([n, v]) => `<tr><td class="cmpm-nm">${esc(n)}</td>${v.map(x => x ? `<td>${brl(x.g)}</td><td>${nf(x.c)}</td><td>${brl(div(x.g, x.c), 2)}</td>` : '<td class="cmpm-mut">—</td><td></td><td></td>').join('')}</tr>`).join('')}</tbody></table>` : `<p class="cmpm-mut">${S.modo === 'ciclo' ? 'Os dados do Google estão por mês calendário: troque para “Mês calendário”.' : 'Sem dados do Google Ads para esses meses em data/google_ads.json.'}</p>`;
    const acoes = S.google?.acoes_conversao_periodo;

    // Criativos
    const cri = S.cri?.criativos || [];
    const tCri = cri.map((c, i) => {
      const [nome, ig, thumb, gasto, cl, ctr, cpc, conv, cart, camp] = c;
      return `<div class="cmpm-cr"><img loading="lazy" src="${esc(thumb)}" alt="${esc(nome)}"><div><div class="cmpm-crt"><span class="cmpm-rk">${i + 1}</span>${esc(nome)}</div><div class="cmpm-mut">${esc(camp)}</div><div>Gasto ${brl(gasto)}${cl ? ` · ${nf(cl)} cliques · CTR ${nf(ctr, 2)}% · CPC ${brl(cpc, 2)}` : ''}</div><div>Conversas ${nf(conv)}${cl ? ` · Carrinho ${nf(cart)}` : ` · ${brl(div(gasto, conv), 2)} por conversa`}</div>${ig ? `<a href="https://www.instagram.com/p/${encodeURIComponent(ig)}/" target="_blank" rel="noopener">Ver no Instagram ↗</a>` : '<div class="cmpm-mut">Criativo flexível, sem post</div>'}</div></div>`;
    }).join('');

    // Achados automáticos
    const ach = [];
    if (M[2] && M[1]) ach.push(`Meta: investimento ${delta(M[2].g, M[1].g)} e conversas de ${nf(M[1].cv)} para <b>${nf(M[2].cv)}</b> (custo por conversa ${brl(div(M[1].g, M[1].cv))} → ${brl(div(M[2].g, M[2].cv))}).`);
    if (G[2] && G[1]) ach.push(`Google: investimento ${delta(G[2].g, G[1].g)}, CPC ${brl(div(G[1].g, G[1].c), 2)} → ${brl(div(G[2].g, G[2].c), 2)}.`);
    if (R[2] && R[1]) ach.push(`Reservas: ${nf(R[2].bk)} bookings ${delta(R[2].bk, R[1].bk)} vs mês anterior${R[3] ? ` e ${delta(R[2].bk, R[3].bk)} vs ano anterior` : ''}; recebido ${brl(R[2].rec)} ${R[3] ? delta(R[2].rec, R[3].rec) + ' vs ano anterior' : ''}.`);
    if (midia[2] && R[2]) ach.push(`${S.modo === 'ciclo' ? 'Meta por booking (Google só em mês calendário)' : 'Mídia paga por booking'}: ${brl(div(midia[1], R[1]?.bk))} → <b>${brl(div(midia[2], R[2].bk))}</b>.`);

    // Correlação e oportunidades
    const co = correlacao(rs[2].fimEf);
    const br2 = d => `${d.slice(8, 10)}/${d.slice(5, 7)}/${d.slice(2, 4)}`;
    const tCorr = co ? `
      <div class="cmpm-kp">
        ${[0, 1, 2].map(l => `<div><div class="cmpm-mut">${l ? `Bookings ${l} semana${l > 1 ? 's' : ''} depois` : 'Mesma semana'}</div><div class="cmpm-big">${co.r[l] == null ? '—' : nf(co.r[l], 2)}</div><div class="cmpm-mut">${forca(co.r[l])} · online ${co.ron[l] == null ? '—' : nf(co.ron[l], 2)}</div></div>`).join('')}
      </div>
      <p style="font-size:.84rem;margin:10px 0">Em ${co.n} semanas (${br2(co.ini)} a ${br2(co.fim)}), o investimento semanal no Meta <b>não acompanha</b> o volume de bookings: a correlação é ${forca(co.r[0])}, inclusive com 1 e 2 semanas de defasagem. Nas ${co.aum.length} semanas em que a verba subiu ≥ 25%, os bookings subiram em ${co.subiu} e caíram ou ficaram iguais nas outras ${co.aum.length - co.subiu}.</p>
      <div class="cmpm-scroll"><table class="cmpm-tb"><thead><tr><th>Semana com aumento</th><th>Investimento Meta</th><th>Bookings</th><th>Online</th><th>Semana seguinte</th></tr></thead><tbody>${co.aum.slice().reverse().map(e => `<tr><td>${br2(e.w)}</td><td>${brl(e.a)} → <b>${brl(e.b)}</b> ${delta(e.b, e.a)}</td><td>${nf(e.bkA)} → <b>${nf(e.bkB)}</b> ${delta(e.bkB, e.bkA)}</td><td>${nf(e.onA)} → ${nf(e.onB)}</td><td>${e.bkN == null ? '—' : nf(e.bkN) + ' bookings'}</td></tr>`).join('')}</tbody></table></div>
      <div class="cmpm-mut" style="margin-top:6px">Pearson entre gasto semanal da conta Meta e bookings confirmados (data da reserva). O Google fica de fora porque só há dados mensais de 3 meses. Correlação não é causalidade: sazonalidade (Carnaval, férias) pesa mais que a verba.</div>` : '<p class="cmpm-mut">Dados insuficientes.</p>';
    const op = [];
    if (co && co.r[0] != null && co.r[0] < 0.2) op.push(['Otimizar Meta para compra, não para visita', 'As campanhas que mais gastam são de Page View: compram cliques baratos (CPC ~R$ 0,15), mas não há relação entre verba e reservas. Testar objetivo Vendas (Purchase/InitiateCheckout) com o pixel e a API de Conversões no checkout do Rezdy.']);
    if (typeof META_DATA !== 'undefined' && META_DATA.d30 && META_DATA.d30.compras_meta != null) op.push(['Corrigir a medição de compras', `O Meta registrou só ${nf(META_DATA.d30.compras_meta)} compra(s) em 30 dias, contra centenas de bookings no Rezdy. No Google, a tag "Purchase" consta como não verificada, e ~98% das conversões são initiate_checkout. Sem a compra medida, nenhuma das duas plataformas consegue otimizar para reserva.`]);
    if (M[2] && M[2].cv > 100) op.push(['Escalar a campanha de mensagem, medindo o fechamento', `Custo por conversa de ${brl(div(M[2].g, M[2].cv))} no último mês. Falta saber quantas conversas viram reserva: marcar as reservas fechadas pelo WhatsApp (canal interno) com a origem “Meta mensagem” para calcular o custo por booking. O aumento de ~30% na verba (19–20/11) não aumentou o volume de conversas, então escalar com novos criativos e públicos, não só com mais orçamento.`]);
    if (G[2] && G[1] && div(G[2].g, G[2].c) && S.google) op.push(['Rever a Search EN RJ no Google', 'A campanha concentra ~72% da verba do Google e o CPC passou de R$ 3,98 (set) para R$ 12,70 (nov), com menos cliques. Os orçamentos foram subidos e cortados mais de 50 vezes, o que reinicia o aprendizado do lance automático. Vale estabilizar o orçamento e revisar termos amplos como “helicopter ride”, que lidera o gasto.']);
    op.push(['Antecipar verba para a alta temporada', 'Fevereiro/26 teve o maior número de bookings do ano (524) com um dos menores investimentos (R$ 8,6 mil no Meta). Já maio e julho tiveram as maiores verbas e poucos bookings. Concentrar a verba nas semanas que antecedem dez–mar e nos feriados, e reduzir na baixa.']);
    if (abSuspeito) op.push(['Recuperar carrinhos abandonados', 'A captura de abandonos caiu de ~400/mês para menos de 50 desde set/26, e o e-mail diário de carrinho abandonado foi desativado em 26/11. Em 2025, os abandonos superavam os bookings: religar a captura e o fluxo de recuperação é receita de baixo custo.']);
    op.push(['Usar os criativos que já funcionam', 'Os UGC de criadores (“sophiablairr”, “mozeialex”, “kikitamkiki”) têm CTR de 5–9% e CPC de R$ 0,12–0,14. O “surfandohorizontes” é o que mais gera conversa fora da campanha de mensagem. Levar esses criativos para a campanha de mensagem e para uma campanha de vendas.']);
    const tOp = `<ol class="cmpm-op">${op.map(([t, d]) => `<li><b>${esc(t)}.</b> ${esc(d)}</li>`).join('')}</ol>`;

    const opts = lista.map(k => `<option value="${k}"${k === S.fim ? ' selected' : ''}>${S.modo === 'ciclo' ? 'Ciclo ' : ''}${nomeMes(k)}</option>`).join('');
    root.innerHTML = `
      <div class="card" style="margin-bottom:16px">
        <div class="cmpm-top">
          <div><div style="font-weight:700;font-size:1.05rem">Comparativo mensal</div><div class="cmpm-mut">Três meses lado a lado e o mesmo mês do ano anterior. Variações do último mês contra o anterior.</div></div>
          <div class="cmpm-ctl">
            <div class="cmpm-seg"><button data-modo="mes" class="${S.modo === 'mes' ? 'on' : ''}">Mês calendário</button><button data-modo="ciclo" class="${S.modo === 'ciclo' ? 'on' : ''}">Ciclo 26→25</button></div>
            <label class="cmpm-mut">Último mês <select id="cmpm-fim" class="dn-sel">${opts}</select></label>
          </div>
        </div>
        ${rs[2].andamento ? `<div class="cmpm-mut" style="margin-top:8px">* Em andamento: dados até ${br(rs[2].fimEf)}.</div>` : ''}
        ${ach.length ? `<ul class="cmpm-ach">${ach.map(a => `<li>${a}</li>`).join('')}</ul>` : ''}
      </div>
      <div class="cmpm-grid">
        <div class="card"><div class="cmpm-h">Investimento em mídia × bookings (12 meses)</div><div style="position:relative;height:260px"><canvas id="cmpm-chart"></canvas></div><div class="cmpm-mut" style="margin-top:6px">Google aparece só nos meses com dados em data/google_ads.json.</div></div>
        <div class="card"><div class="cmpm-h">Mídia paga</div><div class="cmpm-scroll">${tMidia}</div></div>
      </div>
      <div class="cmpm-grid" style="margin-top:16px">
        <div class="card"><div class="cmpm-h">Aumento de investimento × aumento de bookings</div>${tCorr}</div>
        <div class="card"><div class="cmpm-h">Oportunidades</div>${tOp}</div>
      </div>
      <div class="card" style="margin-top:16px"><div class="cmpm-h">Reservas Rezdy (data da reserva)</div><div class="cmpm-scroll">${tRez}</div>${abSuspeito ? '<div class="cmpm-warn">Carrinhos abandonados: a captura caiu a partir de set/26, então o número não é comparável com o ano anterior.</div>' : ''}</div>
      <div class="cmpm-grid" style="margin-top:16px">
        <div class="card"><div class="cmpm-h">Recebido por gateway</div><div class="cmpm-scroll">${tGw}</div></div>
        <div class="card"><div class="cmpm-h">Conversões do Google por ação (${esc(acoes?.periodo || '')})</div>${acoes ? `<table class="cmpm-tb"><tbody>${acoes.acoes.map(([n, v]) => `<tr><td>${esc(n)}</td><td class="cmpm-b">${nf(v, v % 1 ? 2 : 0)}</td></tr>`).join('')}</tbody></table><div class="cmpm-mut" style="margin-top:6px">${esc(acoes.nota)}</div>` : '<p class="cmpm-mut">Sem dados.</p>'}</div>
      </div>
      <div class="card" style="margin-top:16px"><div class="cmpm-h">Campanhas Meta mês a mês</div>${parcial ? `<div class="cmpm-mut" style="margin-bottom:6px">Dados por campanha começam em ${br(cm.inicioDados)}; antes disso só existe o total da conta.</div>` : ''}<div class="cmpm-scroll">${tCamp}</div></div>
      <div class="card" style="margin-top:16px"><div class="cmpm-h">Campanhas Google mês a mês</div><div class="cmpm-scroll">${tGC}</div></div>
      <div style="margin-top:16px">
        <div class="card"><div class="cmpm-h">Meta: semanas com aumento de verba</div><div class="cmpm-mut" style="margin-bottom:6px">Detectado pelo gasto médio diário (≥ +25% e ≥ R$ 20/dia sobre a semana anterior), com o resultado antes → depois.</div><div class="cmpm-scroll">${tAumM}</div></div>
        <div class="card" style="margin-top:16px"><div class="cmpm-h">Google: aumentos de orçamento</div><div class="cmpm-scroll">${tAumG}</div></div>
      </div>
      <div class="card" style="margin-top:16px"><div class="cmpm-h">Criativos com melhor desempenho (${esc(S.cri?.periodo || '')})</div><div class="cmpm-crs">${tCri || '<p class="cmpm-mut">Sem dados.</p>'}</div></div>`;

    desenharGrafico();
  }

  function desenharGrafico() {
    const el = document.getElementById('cmpm-chart');
    if (!el || typeof Chart === 'undefined') return;
    const ks = []; for (let i = 11; i >= 0; i--) ks.push(desloca(S.fim, -i));
    const rs = ks.map(k => efetivo(intervalo(k)));
    const M = rs.map(meta), G = ks.map(google), R = rs.map(rezdy);
    if (S.chart) S.chart.destroy();
    S.chart = new Chart(el, {
      data: {labels: ks.map((k, i) => nomeMes(k) + (rs[i].andamento ? '*' : '')), datasets: [
        {type: 'bar', label: 'Meta', data: M.map(x => x ? Math.round(x.g) : null), backgroundColor: '#6366f1', stack: 'm', yAxisID: 'y'},
        {type: 'bar', label: 'Google', data: G.map(x => x ? Math.round(x.g) : null), backgroundColor: '#06b6d4', stack: 'm', yAxisID: 'y'},
        {type: 'line', label: 'Bookings', data: R.map(x => x ? x.bk : null), borderColor: '#22c55e', backgroundColor: '#22c55e', tension: .3, yAxisID: 'y2'},
      ]},
      options: {responsive: true, maintainAspectRatio: false, interaction: {mode: 'index', intersect: false},
        plugins: {tooltip: {callbacks: {label: c => c.dataset.label + ': ' + (c.dataset.yAxisID === 'y' ? brl(c.parsed.y) : nf(c.parsed.y))}}},
        scales: {y: {stacked: true, ticks: {callback: v => 'R$ ' + nf(v / 1000) + ' mil'}}, y2: {position: 'right', grid: {drawOnChartArea: false}, beginAtZero: true}, x: {stacked: true}}},
    });
  }

  function estilos() {
    if (document.getElementById('cmpm-css')) return;
    const st = document.createElement('style'); st.id = 'cmpm-css';
    st.textContent = `
      .cmpm-top{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:flex-end}
      .cmpm-ctl{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
      .cmpm-seg{display:flex;background:var(--surface2);border:1px solid var(--border);border-radius:10px;padding:3px}
      .cmpm-seg button{background:none;border:0;color:var(--sub);font-size:.78rem;font-weight:600;padding:5px 12px;border-radius:7px;cursor:pointer}
      .cmpm-seg button.on{background:var(--indigo);color:#fff}
      .cmpm-mut{color:var(--sub);font-size:.76rem}
      .cmpm-h{font-weight:600;font-size:.9rem;margin-bottom:10px}
      .cmpm-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:16px;align-items:start}
      .cmpm-scroll{overflow-x:auto}
      .cmpm-tb{width:100%;border-collapse:collapse;font-size:.8rem}
      .cmpm-tb th{font-size:.68rem;text-transform:none;letter-spacing:0;padding:6px 8px;white-space:nowrap;text-align:right}
      .cmpm-tb th:first-child,.cmpm-tb td:first-child{text-align:left}
      .cmpm-tb td{padding:6px 8px;border-bottom:1px solid rgba(51,65,85,.5);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
      .cmpm-tb td.cmpm-nm{white-space:normal;min-width:180px;font-size:.76rem;text-align:left}
      .cmpm-tb .cmpm-b{font-weight:700}
      .cmpm-tb tr.cmpm-hl td{background:rgba(99,102,241,.10)}
      .cmpm-tb tr.cmpm-sec td{color:var(--indigo);font-weight:700;font-size:.72rem;text-transform:uppercase;letter-spacing:.04em;padding-top:12px;text-align:left}
      .cmpm-ach{margin:10px 0 0;padding-left:18px;font-size:.84rem;line-height:1.6}
      .cmpm-warn{margin-top:10px;font-size:.78rem;background:rgba(245,158,11,.12);border-left:3px solid var(--amber);padding:8px 10px;border-radius:4px}
      .cmpm-crs{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px}
      .cmpm-cr{background:var(--surface2);border:1px solid var(--border);border-radius:10px;overflow:hidden;font-size:.76rem}
      .cmpm-cr img{width:100%;aspect-ratio:4/5;object-fit:cover;display:block;background:var(--bg)}
      .cmpm-cr>div{padding:9px 10px;display:grid;gap:3px}
      .cmpm-cr a{color:var(--cyan);font-weight:600;text-decoration:none}
      .cmpm-crt{font-weight:600;font-size:.84rem}
      .cmpm-kp{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
      .cmpm-kp>div{background:var(--surface2);border-radius:8px;padding:10px}
      .cmpm-big{font-size:1.5rem;font-weight:700;font-variant-numeric:tabular-nums}
      .cmpm-op{margin:0;padding-left:18px;font-size:.83rem;line-height:1.55;display:grid;gap:8px}
      .cmpm-rk{display:inline-block;background:var(--indigo);color:#fff;border-radius:4px;font-size:.68rem;padding:0 5px;margin-right:5px}`;
    document.head.appendChild(st);
  }

  // ─── eventos e integração com as abas ──────────────────────────────────────
  function abrir() { estilos(); const root = document.getElementById(ROOT_ID); if (root && !S.rez) root.innerHTML = '<div class="card cmpm-mut">Carregando dados…</div>'; carregar().then(render); }
  document.addEventListener('click', e => {
    const b = e.target.closest(`#${ROOT_ID} [data-modo]`);
    if (!b) return;
    S.modo = b.dataset.modo; try { localStorage.setItem('vr_cmpm_modo', S.modo); } catch (_) {}
    render();
  });
  document.addEventListener('change', e => { if (e.target.id === 'cmpm-fim') { S.fim = e.target.value; render(); } });
  if (typeof window.switchTab === 'function') {
    const orig = window.switchTab;
    window.switchTab = function (tab, btn) { orig(tab, btn); if (tab === 'comparativo') abrir(); };
  }
  if (location.hash === '#comparativo') {
    const go = () => { const btn = document.querySelector('[data-tab-btn="comparativo"]'); window.switchTab('comparativo', btn); };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
  }
})();
