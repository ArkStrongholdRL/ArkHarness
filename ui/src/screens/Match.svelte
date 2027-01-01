<script>
  import strip from '../../../assets/public/hero-compact.png'
  import Icon from '../components/Icon.svelte'
  import Timeline from '../components/Timeline.svelte'

  let { watching, run, facts, decision, forecast, latency, lines, stop } = $props()
  const percent = (p) => (p == null ? '—' : `${Math.round(p * 100)}%`)
</script>

<img src={strip} alt="ArkHarness" draggable="false" />

<div class="bar">
  <strong class="num">{watching ? '观战中' : facts.round ? `第 ${facts.round} 回合` : '准备开局'}</strong>
  {#if watching}
    <span>只识别画面，由你操作游戏</span>
  {:else}
  <dl>
    <div><dt>生命</dt><dd class="num">{decision?.hp ?? '—'}</dd></div>
    <div><dt>资金</dt><dd class="num">{facts.funds ?? '—'}</dd></div>
    <div><dt>商店</dt><dd class="num">{decision?.level ? `${decision.level} 级` : '—'}</dd></div>
    <div><dt>指挥官</dt><dd>{facts.band ?? '—'}</dd></div>
    <div><dt>主盟约</dt><dd>{facts.bond ?? '—'}</dd></div>
    <div><dt>截图延迟</dt><dd class="num" class:warn={latency?.level === 'warn'} class:bad={latency?.level === 'bad'}>{latency ? `${latency.ms} ms` : '—'}</dd></div>
  </dl>
  {/if}
  <button class="solid stop" onclick={stop}><Icon name="stop" size={14} />{run.stopping ? '强制停止' : watching ? '停止观战' : '停止'}</button>
</div>

<div class="columns" class:watching>
  {#if !watching}
  <section class="thinking">
    <h2>当前决策</h2>
    {#if decision}
      <ol>
        {#each decision.options as o}
          <li class:chosen={o.chosen}>
            <span>{o.label}</span><b class="num">{percent(o.prob)}</b>
            <i style:width={percent(o.prob)}></i>
          </li>
        {/each}
      </ol>
    {:else}
      <p class="empty">轮到模型决策时，这里会显示它的选择和把握。</p>
    {/if}
    <dl class="outlook">
      {#if decision?.winProb != null}<div><dt>预计胜率</dt><dd class="num">{percent(decision.winProb)}</dd></div>{/if}
      <div><dt>本回合预计损失</dt><dd class="num">{forecast ? forecast.loss.toFixed(1) : '—'}</dd></div>
      <div class="wide"><dt>敌情</dt><dd>{facts.enemies ?? '—'}</dd></div>
    </dl>
    {#if decision?.bonds.length}
      <h2>盟约</h2>
      <ul>
        {#each decision.bonds as b}
          <li class:active={b.tier > 0}><span>{b.name}</span><b class="num">{b.count} 人{b.layers ? ` · ${b.layers} 层` : ''}</b></li>
        {/each}
      </ul>
    {/if}
  </section>
  {/if}
  <section class="log">
    <h2>对局记录</h2>
    <div><Timeline {lines} /></div>
  </section>
</div>

<style>
  img { flex: none; display: block; width: 100%; max-height: 110px; object-fit: cover; object-position: 0 50%; }
  .bar { display: flex; align-items: center; gap: 36px; padding: 14px var(--pad); background: var(--panel); border-bottom: 1px solid var(--line); }
  strong { font-size: 22px; }
  dt { color: var(--muted); }
  .bar span { flex: 1; }
  .columns.watching { grid-template-columns: 1fr; }
  .bar dl { flex: 1; display: flex; gap: 32px; }
  .bar dd { font-size: 15px; font-weight: 600; }
  .bar dd.warn { color: var(--amber); }
  .bar dd.bad { color: var(--danger); }
  .columns { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 6fr); }
  section { min-height: 0; padding: 20px var(--pad); }
  .thinking { overflow-y: auto; background: var(--panel); }
  .log { display: flex; flex-direction: column; }
  .log div { flex: 1; min-height: 0; margin-top: 6px; }
  ol { margin-top: 14px; list-style: none; }
  ol li { position: relative; display: flex; justify-content: space-between; padding: 11px 12px; margin-bottom: 6px; color: var(--muted); background: var(--field); }
  ol span, ol b { position: relative; z-index: 1; }
  ol i { position: absolute; inset: 0 auto 0 0; background: var(--raised); transition: width .25s; }
  .chosen { color: var(--ink); font-size: 15px; font-weight: 600; }
  .chosen i { background: var(--amber-dim); border-left: 3px solid var(--amber); }
  .chosen b { color: var(--amber); }
  .empty { margin-top: 14px; color: var(--muted); }
  .outlook { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 22px 0 26px; }
  ul { display: grid; grid-template-columns: 1fr 1fr; gap: 0 28px; margin: 8px 0 0; padding: 0; list-style: none; }
  ul li { display: flex; justify-content: space-between; padding: 7px 0; color: var(--faint); border-bottom: 1px solid var(--line); }
  ul b { font-weight: 400; }
  ul .active { color: var(--ink); }
  .outlook dd { font-size: 18px; font-weight: 600; }
  .outlook .wide { grid-column: 1 / -1; }
  @media (max-height: 640px) {
    img { max-height: 76px; }
    .bar { padding-block: 10px; }
    section { padding-block: 14px; }
    ol { margin-top: 10px; }
    ol li { padding-block: 7px; margin-bottom: 4px; }
    .outlook { gap: 10px 16px; margin: 14px 0 16px; }
    ul li { padding-block: 5px; }
  }
  .outlook .wide dd { font-size: 14px; font-weight: 400; }
</style>
