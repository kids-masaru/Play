import { useState } from 'react';
import { LineChart, Line, ResponsiveContainer, ReferenceLine, Tooltip, XAxis, YAxis } from 'recharts';
import './research-comparison.css';

const STRATEGIES = [
  { key: 'codex/1', label: 'Codex 1番手', color: '#567789' },
  { key: 'codex/2', label: 'Codex 2番手', color: '#1956a6' },
  { key: 'jev/codex/2', label: 'Jevで並べ替えた2番手', color: '#007c73' },
  { key: 'agree/gemini+claude/2', label: 'Gemini・Claudeの2番手一致', color: '#87519b' },
];
const METRICS = [
  ['roi_pct', '回収率'],
  ['hit_rate_pct', '的中率'],
  ['roi_without_top3_wins_pct', '上位3的中を除いた回収率'],
];
const PILOT_NAMES = {
  claude: ['Sonnet 5.5', 'Opus 5.5'],
  codex: ['現行Codex', 'GPT-6.3 Astra'],
  gemini: ['Gemini 3.6 Flash', 'Gemini 4 Neon'],
};
const RANKS = [['all', '5点すべて'], ['1', '1番手'], ['2', '2番手'], ['3', '3番手'],
  ['1+2', '1・2番手'], ['1+3', '1・3番手'], ['2+3', '2・3番手']];
const formatPercent = value => Number.isFinite(value) ? `${value.toFixed(1)}%` : '—';
const formatYen = value => Number.isFinite(value)
  ? `${value > 0 ? '+' : ''}${value.toLocaleString('ja-JP')}円` : '—';
const labelRank = rank => rank.replaceAll('+', '・').replaceAll('-', '・');
const nameModel = model => ({ codex: 'Codex', claude: 'Claude', gemini: 'Gemini', all_models: '全モデル' })[model] || model;

function strategyLabel(key) {
  const [first, second, third] = key.split('/');
  if (first === 'jev') return `Jev（${nameModel(second)}候補） ${third}番手`;
  if (first === 'agree') return `${second.split('+').map(nameModel).join('＋')} ${labelRank(third)}番手一致`;
  return `${nameModel(first)} ${labelRank(second)}番手`;
}

function Bars({ rows, field }) {
  const values = rows.map(row => row.metrics?.[field]);
  const roi = field !== 'hit_rate_pct';
  const max = Math.max(roi ? 120 : 100, ...values.filter(Number.isFinite));
  return <div className="research-bars">
    {rows.map(({ key, label, color }, index) => {
      const value = values[index];
      return <div className="research-bar-row" key={key}>
        <span>{label}</span>
        <div className="research-bar-track" aria-hidden="true">
          {roi && <i className="research-break-even" style={{ left: `${100 / max * 100}%` }} />}
          <i className="research-bar-fill" style={{ width: `${(value ?? 0) / max * 100}%`, background: color }} />
        </div>
        <strong>{formatPercent(value)}</strong>
      </div>;
    })}
    {roi && <small className="research-chart-note">破線は損益分岐点の100%</small>}
  </div>;
}

function MethodDetails({ methods }) {
  const measured = Object.entries(methods).filter(([, row]) => row.same_races > 0);
  if (!measured.length) return null;
  return <details className="research-details">
    <summary>3番手・2点組・モデル一致の詳細</summary>
    <p>各行は対照と両方の買い目が揃ったレースで比較しています。不一致時はCodexの2番手を使います。</p>
    <div className="research-table-wrap">
      <table>
        <thead><tr><th scope="col">選び方</th><th scope="col">共通</th><th scope="col">的中率</th>
          <th scope="col">回収率</th><th scope="col">対照の回収率</th><th scope="col">一致件数</th></tr></thead>
        <tbody>{measured.map(([key, row]) =>
          <tr key={key}>
            <th scope="row">{strategyLabel(key)}</th><td>{row.same_races}</td>
            <td>{formatPercent(row.both_available?.hit_rate_pct)}</td>
            <td>{formatPercent(row.both_available?.roi_pct)}</td>
            <td>{formatPercent(row.baseline_both_available?.roi_pct)}</td><td>{row.matched ?? '—'}</td>
          </tr>)}</tbody>
      </table>
    </div>
  </details>;
}

function PickComparison({ picks, start }) {
  const [metric, setMetric] = useState('roi_pct');
  const common = picks.primary_common_races;
  const goal = picks.sample_goal;
  const rows = STRATEGIES.map(strategy => ({ ...strategy, metrics: picks.primary_common?.[strategy.key] }));
  const trend = picks.primary_timeline || [];
  return <article className="research-panel">
    <div className="research-panel-heading">
      <div>
        <h4>買い目の選び方</h4>
        <p>{start}から、同じレースで1点100円として比較します。</p>
      </div>
      <span className="research-tag">{common < goal ? '検証データ蓄積中' : '判定の目安に到達'}</span>
    </div>
    <div className="research-counts">
      <div><span>締切前に保存</span><strong>{picks.captured}<small> / {picks.target_races}件</small></strong></div>
      <div><span>結果が確定</span><strong>{picks.settled}<small> 件</small></strong></div>
      <div><span>4方式すべてで比較</span><strong>{common}<small> / 目安{goal}件</small></strong></div>
    </div>
    <progress className="research-progress" max={goal} value={Math.min(common, goal)} aria-label="比較件数の進捗" />
    {common > 0 ? <>
      <div className="research-control">
        <label htmlFor="pick-metric">表示する指標</label>
        <select id="pick-metric" value={metric} onChange={event => setMetric(event.target.value)}>
          {METRICS.map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select>
      </div>
      <Bars rows={rows} field={metric} />
      <ul className="research-deltas">
        {rows.filter(row => row.key !== 'codex/2').map(row =>
          <li key={row.key}><span>{row.label}</span><strong>{formatYen(row.metrics?.delta_yen_per_race)}</strong>
            <small>{row.metrics?.ci95 ? `95%区間 ${row.metrics.ci95.map(formatYen).join(' 〜 ')}` : '95%区間は10開催日から'}</small>
          </li>)}
      </ul>
      <p className="research-chart-note">損益差はCodexの2番手を基準にした1レース当たりの額です。</p>
      <p className="research-chart-note">GeminiとClaudeの2番手が一致しない場合は、Codexの2番手を使います。</p>
    </> : <div className="research-empty">
      <strong>比較できる確定結果を待っています</strong>
      <span>4方式の買い目が揃ったレースから、回収率と的中率のグラフが表示されます。</span>
    </div>}
    {trend.length >= 2 && <figure className="research-trend">
      <figcaption>共通レースの累積収支</figcaption>
      <div className="research-legend">{STRATEGIES.map(({ key, color, label }) =>
        <span key={key}><i style={{ backgroundColor: color }} />{label}</span>)}</div>
      <ResponsiveContainer width="100%" height={220} minWidth={0}>
        <LineChart data={trend} margin={{ top: 10, right: 12, left: 0, bottom: 6 }}>
          <XAxis dataKey="date" tickFormatter={value => value.slice(5).replace('-', '/')} minTickGap={22} fontSize={11} />
          <YAxis tickFormatter={formatYen} width={76} fontSize={11} />
          <Tooltip formatter={formatYen} />
          <ReferenceLine y={0} stroke="#8698ab" strokeDasharray="4 4" />
          {STRATEGIES.map(({ key, color, label }) => <Line key={key} name={label} dataKey={key} stroke={color}
            strokeWidth={2} dot={false} isAnimationActive={false} />)}
        </LineChart>
      </ResponsiveContainer>
    </figure>}
    <MethodDetails methods={picks.by_strategy || {}} />
  </article>;
}

export function VenueMotorComparison({ trial }) {
  const methods = [
    { key: 'baseline', label: 'Codexの2・3番手', stress: trial.baseline_stress_roi_pct },
    { key: 'challenger', label: '当地＋モーターで最大1点差し替え', stress: trial.challenger_stress_roi_pct },
  ];
  return <article className="research-panel" id="venue-motor-comparison">
    <div className="research-panel-heading">
      <div>
        <h4>当地・モーターで1点差し替え</h4>
        <p>{trial.start}からの累計。同じレースで各100円の2点を仮想購入します。</p>
      </div>
    </div>
    <div className="research-counts">
      <div><span>比較できたレース</span><strong>{trial.settled}<small> / 保存済み{trial.saved}件</small></strong></div>
      <div><span>新たに拾った的中</span><strong>{trial.settled ? trial.gained_hits : '—'}<small> 件</small></strong></div>
      <div><span>取り逃した的中</span><strong>{trial.settled ? trial.lost_hits : '—'}<small> 件</small></strong></div>
    </div>
    {trial.settled > 0 ? <>
      <div className="research-table-wrap">
        <table className="research-venue-motor-table">
          <thead><tr><th scope="col">選び方</th><th scope="col">的中</th><th scope="col">回収率</th>
            <th scope="col">高配当を除く回収率</th></tr></thead>
          <tbody>{methods.map(({ key, label, stress }) => <tr key={key}>
            <th scope="row">{label}</th><td>{trial[key].hits}件</td>
            <td>{formatPercent(trial[key].roi_pct)}</td><td>{formatPercent(stress)}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="research-chart-note">差し替えは{trial.changed}レース。どちらかが的中したうち払戻の大きい上位3レース（今回{trial.excluded_races}件）を、両方の投資額と払戻額から外して再計算します。</p>
      {trial.hit_changes?.length > 0 && <details className="research-details">
        <summary>的中が入れ替わったレース</summary>
        <div className="research-table-wrap">
          <table className="research-venue-motor-table">
            <thead><tr><th scope="col">レース</th><th scope="col">差し替え後</th><th scope="col">確定着順</th>
              <th scope="col">払戻（100円）</th></tr></thead>
            <tbody>{trial.hit_changes.map(row => {
              const [date, venue, number] = row.race_id.split('_');
              return <tr key={row.race_id}>
                <th scope="row">{date.slice(0, 4)}/{date.slice(4, 6)}/{date.slice(6)} {venue}{number}R</th>
                <td>{row.outcome === 'gained' ? '拾えた' : '取り逃した'}</td>
                <td>{row.result}</td><td>{row.payout.toLocaleString('ja-JP')}円</td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      </details>}
    </> : <p className="research-chart-note">{trial.saved ? '締切前の買い目を保存済みです。確定結果を待っています。' : '締切前に比較用の2点が揃うと、ここに成績が表示されます。'}</p>}
    {trial.missing_inputs > 0 && <p className="research-chart-note">比較用の2点を締切前に保存できなかった{trial.missing_inputs}レースは、集計から外しています。</p>}
    <details className="research-details">
      <summary>差し替えの条件</summary>
      <p>Codex・Gemini・Claudeのうち2モデル以上が2・3番手に挙げた候補を、Codexの2点と比べます。
        選手の当地成績と同じ会場・番号のモーターの過去45日成績を前日までの結果から計算し、1着艇に最も重みを置きます。
        条件が合うときは1点だけ差し替えます。個別の返還は集計に含みません。</p>
    </details>
  </article>;
}

function Pilot({ run }) {
  const [rank, setRank] = useState('all');
  const names = PILOT_NAMES[run.family] || ['対照モデル', '比較モデル'];
  const comparison = rank === 'all' ? run.both_predicted : run.by_rank_both_predicted?.[rank];
  const rows = ['control', 'challenger'].map((key, index) =>
    ({ key, label: names[index], color: ['#1956a6', '#007c73'][index], metrics: comparison?.[key] }));
  const labelDate = run.date ? run.date.slice(5).replace('-', '/') : '';
  return <section className="research-pilot" aria-label={names.join('と')}>
    <div className="research-panel-heading">
      <div><h5>{names.join(' と ')}</h5><p>{labelDate} · 共通で採点 {run.common} / {run.target_races}件</p></div>
      <span className="research-tag">初期試行</span>
    </div>
    <div className="research-model-grid">
      {rows.map(({ key, label }) => {
        const arm = run.arms?.[key];
        return <div key={key}>
          <strong>{label}</strong>
          <span>{arm?.predicted ?? 0}/{run.target_races}件を締切前に保存
            {arm?.elapsed_seconds != null && ` · ${arm.elapsed_seconds.toFixed(1)}秒`}
            {arm?.reported_cost_usd != null && ` · $${arm.reported_cost_usd.toFixed(3)}`}</span>
          {arm?.status !== 'ok' && <small>{arm?.predicted ? '一部の予測を取得' : '予測を取得できませんでした'}</small>}
        </div>;
      })}
    </div>
    {run.common > 0 ? <>
      <label className="research-control">
        採点する買い目
        <select value={rank} onChange={event => setRank(event.target.value)}>
          {RANKS.map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select>
      </label>
      <Bars rows={rows} field="roi_pct" />
      <p className="research-chart-note">
        {names[0]}は{rows[0].metrics?.hits ?? '—'}件、{names[1]}は{rows[1].metrics?.hits ?? '—'}件的中。
        1レース当たりの差は{formatYen(comparison?.challenger?.delta_yen_per_race)}です。
        {run.common < 30 && ' 少数のため参考値です。'}
      </p>
    </> : <p className="research-chart-note">{run.both_predicted_races ? '両モデルの予測を保存済み。結果の反映待ちです。' : '比較できる共通の予測を待っています。'}</p>}
    {run.family === 'codex' && Object.values(run.arms || {}).some(arm => arm.predicted && !arm.resolved_model) &&
      <p className="research-chart-note">表示名は試行時の指定です。実際に応答したモデル名は確認できていません。</p>}
  </section>;
}

export default function ResearchComparison({ research }) {
  return <section id="research" className="comparison-table-card research-card">
    <div className="simple-section-heading">
      <div><h3>予測研究の進み具合</h3><p>選ぶ買い目や使うモデルを変えると、成績がどう変わるかを確かめています。</p></div>
    </div>
    {!research?.pick_strategies ? <div className="research-empty">研究データの更新後に比較が表示されます。</div> : <>
      {research.pick_strategies.venue_motor && <VenueMotorComparison trial={research.pick_strategies.venue_motor} />}
      <PickComparison picks={research.pick_strategies} start={research.start} />
      <article className="research-panel">
        <div className="research-panel-heading">
          <div><h4>モデルを替えたときの差</h4><p>同じ朝データと同じ点数で比較します。</p></div>
        </div>
        {research.astra_scheduled_date && <p className="research-pending">
          {research.astra_schedule_expired
            ? `現行CodexとAstraは ${research.astra_scheduled_date} の試行が実行されませんでした。`
            : `現行CodexとAstraは ${research.astra_scheduled_date} の朝データで初回試行を予定しています。`}
        </p>}
        {(research.model_pilots || []).map((run, index) =>
          <Pilot run={run} key={`${run.family}-${run.date}-${index}`} />)}
        {!research.model_pilots?.length && !research.astra_scheduled_date &&
          <div className="research-empty">モデルの試行結果を待っています。</div>}
      </article>
    </>}
  </section>;
}
