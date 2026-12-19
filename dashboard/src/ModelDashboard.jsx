import React, { useEffect, useMemo, useState } from 'react';
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { VenueMotorComparison } from './ResearchComparison';

const PERIOD_LABEL = { weekly: '直近7日', monthly: '直近30日', total: '全期間' };

const formatYen = (value, signed = true) => {
  const amount = Math.round(Number(value) || 0);
  const sign = signed ? (amount >= 0 ? '+' : '-') : '';
  return `${sign}¥${Math.abs(amount).toLocaleString()}`;
};

const formatPercent = value => value == null ? '—' : `${Number(value).toFixed(1)}%`;

const MODEL_ICONS = {
  stakes_gemini: './model-icons/gemini.svg',
  stakes_grok: './model-icons/grok.svg',
  stakes_gemmaft: './model-icons/learned-gemini.svg',
  stakes_gemmaclaude: './model-icons/learned-claude.svg',
  stakes_gemmagrokx: './model-icons/learned-grokx.svg',
  stakes_codex: './model-icons/codex.svg',
  stakes_claude: './model-icons/claude.svg',
};

const JEV_ARM_META = {
  codex_raw: {
    label: 'Codex単体',
    short: 'C',
    detail: 'Codexの元買い目をすべて購入',
    metricKey: 'raw_portfolio',
  },
  codex_jev: {
    label: 'Codex → Jev',
    short: 'C→J',
    detail: 'Codex候補からJevが1点選択',
    metricKey: 'forced_selected',
  },
  claude_raw: {
    label: 'Claude単体',
    short: 'Cl',
    detail: 'Claudeの元買い目をすべて購入',
    metricKey: 'raw_portfolio',
  },
  claude_jev: {
    label: 'Claude → Jev',
    short: 'Cl→J',
    detail: 'Claude候補からJevが1点選択',
    metricKey: 'forced_selected',
  },
  all_models_jev: {
    label: '全モデル → Jev',
    short: 'ALL→J',
    detail: '全モデル候補からJevが1点選択',
    metricKey: 'forced_selected',
  },
  // 心得集あり版（2026-10 追加）。朝バッチの最後に予測・判定される
  codex_playbook_raw: {
    label: 'Codex（心得集）単体',
    short: 'C+',
    detail: '心得集ありCodexの買い目をすべて購入',
    metricKey: 'raw_portfolio',
  },
  codex_playbook_jev: {
    label: 'Codex（心得集） → Jev',
    short: 'C+→J',
    detail: '心得集ありCodexの候補からJevが1点選択',
    metricKey: 'forced_selected',
  },
  claude_playbook_raw: {
    label: 'Claude（心得集）単体',
    short: 'Cl+',
    detail: '心得集ありClaudeの買い目をすべて購入',
    metricKey: 'raw_portfolio',
  },
  claude_playbook_jev: {
    label: 'Claude（心得集） → Jev',
    short: 'Cl+→J',
    detail: '心得集ありClaudeの候補からJevが1点選択',
    metricKey: 'forced_selected',
  },
};

const VALUE_ARM_META = {
  value_raw_control: {
    label: '元の候補順位',
    short: 'RAW',
    detail: '支持数順の先頭1点を毎回100円',
  },
  value_fixed_jev: {
    label: '固定Jev',
    short: 'JEV',
    detail: 'Jev 1.13.0の購入可否＋候補選択',
  },
  value_score: {
    label: '価値スコア',
    short: 'EV',
    detail: '校正済みの保守的期待値が正の先頭1点',
  },
  value_score_jev: {
    label: '価値スコア＋Jev',
    short: 'EV→J',
    detail: '正の価値候補から固定Jevが1点選択',
  },
};

const Direction = ({ model, period }) => {
  if (!model.n) return <span className="change neutral">計測前</span>;
  if (model.roi_change == null) return <span className="change neutral">比較なし</span>;
  const label = period === 'weekly' ? '前7日比' : period === 'monthly' ? '前30日比' : '前期間比';
  if (model.direction === 'up') return <span className="change up">{label} ↑{model.roi_change.toFixed(1)}pt</span>;
  if (model.direction === 'down') return <span className="change down">{label} ↓{Math.abs(model.roi_change).toFixed(1)}pt</span>;
  return <span className="change neutral">{label} →{model.roi_change >= 0 ? '+' : ''}{model.roi_change.toFixed(1)}pt</span>;
};

const CHARTS = {
  profit: {
    title: '期間内の累積収支',
    description: '最終的に資金が増えているかを確認します。',
    prefix: 'profit_',
    reference: 0,
  },
  rollingRoi: {
    title: '7日移動ROI',
    description: '直近7日だけを切り出し、最近の投資効率が改善しているかを確認します。',
    prefix: 'roi_',
    reference: 100,
  },
  dailyProfit: {
    title: '日別収支',
    description: '利益が継続しているか、一度の大当たりに偏っているかを確認します。',
    prefix: 'daily_profit_',
    reference: 0,
  },
  drawdown: {
    title: '損失幅（ドローダウン）',
    description: '直近の最高収支から、どこまで資金が減ったかを確認します。',
    prefix: 'drawdown_',
    reference: 0,
  },
};

// CLV（Closing Line Value）セクション。ROIとは独立の"妙味の先取り"指標。
// clv_summary.json（compute_clv.py が生成）を独立取得。ファイルが無い／未蓄積でも安全に何も出さない。
export const ClvSection = () => {
  const [clv, setClv] = useState(null);
  useEffect(() => {
    fetch(`./daily_data/clv_summary.json?t=${Date.now()}`)
      .then(res => res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`)))
      .then(setClv)
      .catch(() => setClv(null));
  }, []);

  if (!clv || !clv.models) return null;
  const entries = Object.entries(clv.models);
  if (!entries.length) return null;

  return <section className="comparison-table-card">
    <div className="simple-section-heading">
      <div>
        <h3>CLV（妙味の先取り）</h3>
        <p>予測時点(朝)→締切のオッズの動きから、当たり外れと無関係に「良いオッズを先取りできたか」を測る指標。プラスほど締切前に妙味を見抜けています（ROIより運に左右されにくい）。</p>
      </div>
    </div>
    <div className="model-ranking-list">
      {entries.map(([key, m]) => {
        const accruing = m.status !== 'active';
        const noData = m.graded_races == null || m.graded_races === 0;
        return <article className="model-ranking-card" key={key}>
          <div className="model-card-top">
            <strong className="model-card-name">{m.label || key}</strong>
            <strong className={`model-card-profit ${noData ? '' : (m.avg_clv_pp >= 0 ? 'value-positive' : 'value-negative')}`}>
              {noData ? '蓄積中' : `${m.avg_clv_pp >= 0 ? '+' : ''}${m.avg_clv_pp.toFixed(2)}pp`}
            </strong>
            {accruing && <span className="change neutral">{noData ? '締切オッズ待ち' : '暫定'}</span>}
          </div>
          <div className="model-card-metrics">
            <div><span>平均CLV</span><strong className={noData ? '' : (m.avg_clv_pp >= 0 ? 'value-positive' : '')}>{noData ? '—' : `${m.avg_clv_pp >= 0 ? '+' : ''}${m.avg_clv_pp.toFixed(2)}pp`}</strong></div>
            <div><span>プラス率</span><strong>{noData ? '—' : `${m.positive_rate_pct}%`}</strong></div>
            <div><span>採点レース</span><strong>{m.graded_races || 0}</strong></div>
          </div>
        </article>;
      })}
    </div>
  </section>;
};

// Jevは実購入へ接続せず、元モデルとJev選択を同じ確定結果で比較する。
export const JevPairingSection = () => {
  const [pairing, setPairing] = useState(null);
  const [loadError, setLoadError] = useState(false);

  useEffect(() => {
    fetch(`./daily_data/jev_pairing_performance.json?t=${Date.now()}`)
      .then(res => res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`)))
      .then(payload => {
        setPairing(payload);
        setLoadError(false);
      })
      .catch(() => setLoadError(true));
  }, []);

  const arms = pairing?.arms || {};
  const valueExperiment = pairing?.value_experiment || {};
  const valueArms = valueExperiment.arms || {};
  const valueDiffs = valueExperiment.profit_difference_vs_raw || {};
  return <section className="comparison-table-card jev-pairing-section">
    <div className="simple-section-heading jev-pairing-heading">
      <div>
        <h3>Jev 組み合わせ比較</h3>
        <p>元モデルの買い目と、Jevが1点に絞った場合を確定結果で比較します。実購入には反映していません。</p>
      </div>
      <span className="sample-status">シャドー実験</span>
    </div>
    {loadError
      ? <div className="jev-pairing-empty">初回集計待ちです。次回の自動更新後から成績が表示されます。</div>
      : <>
        <div className="jev-pairing-meta">
          <span>確定結果の最終日: <strong>{pairing?.latest_result_date || 'まだありません'}</strong></span>
          <span>最大の当たりを除いたROIも必ず併記します。</span>
        </div>
        <div className="model-ranking-list jev-ranking-list">
          {Object.entries(JEV_ARM_META).map(([armId, meta]) => {
            const arm = arms[armId] || {};
            const metric = arm[meta.metricKey] || {};
            const firstPick = arm.forced_selected || {};
            const measured = Number(metric.purchased_races || 0) > 0;
            const profit = Number(metric.profit_yen || 0);
            return <article className="model-ranking-card jev-ranking-card" key={armId}>
              <div className="model-card-top">
                <span className="jev-arm-icon" aria-hidden="true">{meta.short}</span>
                <span className="model-card-name">
                  <strong>{meta.label}</strong>
                  <small>{meta.detail}</small>
                </span>
                <strong className={`model-card-profit ${measured ? (profit >= 0 ? 'value-positive' : 'value-negative') : ''}`}>
                  {measured ? formatYen(profit) : '蓄積中'}
                </strong>
                <span className="change neutral">{metric.purchased_races || 0}件</span>
              </div>
              <div className="model-card-metrics jev-card-metrics">
                <div><span>ROI</span><strong className={metric.roi_pct >= 100 ? 'value-positive' : ''}>{formatPercent(metric.roi_pct)}</strong></div>
                <div><span>最大当たり除外ROI</span><strong className={metric.roi_without_largest_win_pct >= 100 ? 'value-positive' : ''}>{formatPercent(metric.roi_without_largest_win_pct)}</strong></div>
                <div><span>的中率</span><strong>{formatPercent(metric.hit_rate_pct)}</strong><small>{metric.hits || 0}/{metric.purchased_races || 0}</small></div>
              </div>
              <div className="jev-card-note">
                <span>最大損失幅 {measured ? formatYen(metric.max_drawdown_yen, false) : '—'}</span>
                {arm.type === 'raw_model' && <span>先頭1点のROI {formatPercent(firstPick.roi_pct)}</span>}
              </div>
            </article>;
          })}
        </div>
        <div className="simple-section-heading jev-pairing-heading" style={{ marginTop: '1.5rem' }}>
          <div>
            <h3>価値スコア 4アーム比較</h3>
            <p>{valueExperiment.main_metric || '同じ候補・同じ100円で、見送りも0円として比較します。'}</p>
          </div>
          <span className="sample-status">
            {valueExperiment.common_graded_races || 0}/500件
          </span>
        </div>
        <div className="jev-pairing-meta">
          <span>スコア版: <strong>{valueExperiment.score_version || '蓄積開始待ち'}</strong></span>
          <span>固定Jev: <strong>{valueExperiment.fixed_jev_model || 'jev-1.13.0'}</strong></span>
        </div>
        <div className="model-ranking-list jev-ranking-list">
          {Object.entries(VALUE_ARM_META).map(([armId, meta]) => {
            const metric = valueArms[armId] || {};
            const diff = valueDiffs[armId] || {};
            const measured = Number(metric.purchased_races || 0) > 0;
            const profit = Number(metric.profit_yen || 0);
            return <article className="model-ranking-card jev-ranking-card" key={armId}>
              <div className="model-card-top">
                <span className="jev-arm-icon" aria-hidden="true">{meta.short}</span>
                <span className="model-card-name">
                  <strong>{meta.label}</strong>
                  <small>{meta.detail}</small>
                </span>
                <strong className={`model-card-profit ${measured ? (profit >= 0 ? 'value-positive' : 'value-negative') : ''}`}>
                  {measured ? formatYen(profit) : '蓄積中'}
                </strong>
                <span className="change neutral">購入 {metric.purchased_races || 0}件</span>
              </div>
              <div className="model-card-metrics jev-card-metrics">
                <div><span>ROI</span><strong className={metric.roi_pct >= 100 ? 'value-positive' : ''}>{formatPercent(metric.roi_pct)}</strong></div>
                <div><span>最大当たり除外ROI</span><strong>{formatPercent(metric.roi_without_largest_win_pct)}</strong></div>
                <div><span>的中率</span><strong>{formatPercent(metric.hit_rate_pct)}</strong><small>{metric.hits || 0}/{metric.purchased_races || 0}</small></div>
              </div>
              <div className="jev-card-note">
                <span>対象全体 {metric.graded_races || 0}件</span>
                {armId !== 'value_raw_control' && <span>元順位との差 {diff.mean_diff_yen == null ? '—' : `${diff.mean_diff_yen >= 0 ? '+' : ''}${diff.mean_diff_yen.toFixed(1)}円/対象`}</span>}
              </div>
            </article>;
          })}
        </div>
      </>}
  </section>;
};

const ModelDashboard = ({ period = 'weekly' }) => {
  const [data, setData] = useState(null);
  const [venueMotorTrial, setVenueMotorTrial] = useState(null);
  const [error, setError] = useState('');
  const [chartMode, setChartMode] = useState('rollingRoi');
  const [mobileModel, setMobileModel] = useState('combined');
  const [isCompact, setIsCompact] = useState(() => window.matchMedia('(max-width: 760px)').matches);

  useEffect(() => {
    const cb = `?t=${Date.now()}`;
    fetch(`./daily_data/model_performance.json${cb}`)
      .then(response => response.ok ? response.json() : Promise.reject(new Error(`HTTP ${response.status}`)))
      .then(setData)
      .catch(() => setError('モデル比較データを読み込めませんでした。次回の自動更新後にもう一度お試しください。'));
    fetch(`./daily_data/overview.json${cb}`)
      .then(response => response.ok ? response.json() : null)
      .then(overview => setVenueMotorTrial(overview?.research?.pick_strategies?.venue_motor ?? null))
      .catch(() => setVenueMotorTrial(null));
  }, []);

  useEffect(() => {
    const media = window.matchMedia('(max-width: 760px)');
    const handleChange = event => setIsCompact(event.matches);
    media.addEventListener('change', handleChange);
    return () => media.removeEventListener('change', handleChange);
  }, []);

  const periodData = data?.periods?.[period];
  const current = useMemo(() => periodData?.dashboard
    ? { ...periodData, ...periodData.dashboard }
    : periodData, [periodData]);
  const chartModels = useMemo(() => current ? [
    { key: 'combined', short: '全モデル合計', color: '#111827' },
    ...current.models
      .filter(model => model.n > 0)
      .map(model => ({ key: model.key, short: model.short, color: model.color })),
  ] : [], [current]);
  const visibleChartModels = chartMode === 'dailyProfit'
    ? chartModels.filter(model => model.key === mobileModel)
    : isCompact
      ? chartModels.filter(model => model.key === 'combined' || model.key === mobileModel)
      : chartModels;

  if (error) return <div className="comparison-empty">{error}</div>;
  if (!current) return <div className="comparison-empty">モデル成績を読み込み中です…</div>;

  const combined = current.combined;
  const measuredModels = current.models.filter(model => model.n > 0);
  const positiveModels = measuredModels.filter(model => model.profit > 0).length;
  const improvingModels = measuredModels.filter(model => model.direction === 'up').length;
  const leader = measuredModels[0];
  const growthCandidate = [...current.models]
    .filter(model => model.roi_change != null && model.roi_change > 0 && model.n >= 30)
    .sort((a, b) => b.roi_change - a.roi_change)[0];
  const comparisonLabel = period === 'weekly' ? '前7日比' : period === 'monthly' ? '前30日比' : '前期間比';
  const chart = CHARTS[chartMode];
  const chartIsPercent = chartMode === 'rollingRoi';

  return <main className="model-dashboard model-dashboard-simple">
    <section className="comparison-intro">
      <div>
        <span className="comparison-kicker">MODEL PERFORMANCE</span>
        <h2>モデル比較</h2>
        <p>利益・投資効率・損失の大きさを、同じ期間と計算方法で比較します。</p>
      </div>
      <div className="comparison-date">
        <strong>{PERIOD_LABEL[period]}</strong>
        <span>{current.start_date || '開始'} 〜 {current.end_date || '—'}</span>
      </div>
    </section>

    {venueMotorTrial && <VenueMotorComparison trial={venueMotorTrial} />}

    <section className="combined-panel">
      <div className="combined-heading">
        <div><span>全モデル合計</span><small>重複買い目もモデルごとに別口で計算</small></div>
        <strong className={combined.profit >= 0 ? 'value-positive' : 'value-negative'}>{formatYen(combined.profit)}</strong>
      </div>
      <div className="combined-metrics">
        <div><span>ROI</span><strong className={combined.roi >= 100 ? 'value-positive' : ''}>{formatPercent(combined.roi)}</strong><small>100%以上で投資額超え</small></div>
        <div><span>的中率</span><strong>{formatPercent(combined.hit_rate)}</strong><small>{combined.hits} / {combined.n}予測</small></div>
        <div><span>最大損失幅</span><strong className="value-negative">{formatYen(combined.max_drawdown, false)}</strong><small>期間中の最大下落幅</small></div>
        <div className="combined-invest"><span>総投資</span><strong>{formatYen(combined.invest, false)}</strong><small>延べ{combined.n}予測</small></div>
      </div>
    </section>

    <section className="comparison-summary-line" aria-label="期間の要約">
      <span className="summary-signal leader"><small>今いちばん良い</small><strong>{leader?.short || '—'} · {leader ? formatYen(leader.profit) : '—'}</strong></span>
      <span className="summary-signal growth"><small>上向き候補</small><strong>{growthCandidate?.short || '該当なし'}{growthCandidate ? ` · ${comparisonLabel} +${growthCandidate.roi_change.toFixed(1)}pt` : ''}</strong></span>
      <span className="summary-signal context"><small>全体の様子</small><strong>黒字 {positiveModels}/{measuredModels.length}・改善 {improvingModels}モデル</strong></span>
    </section>

    <section className="comparison-table-card">
      <div className="simple-section-heading">
        <div><h3>モデル別ランキング</h3><p>収支が高い順。的中率だけでなく、ROIと最大損失も合わせて判断します。</p></div>
      </div>
      <div className="model-ranking-list">
        {current.models.map(model => <article className="model-ranking-card" key={model.key}>
          <div className="model-card-top">
            <img className="model-icon" src={MODEL_ICONS[model.key]} alt="" />
            <strong className="model-card-name">{model.label}</strong>
            <strong className={`model-card-profit ${model.n ? (model.profit >= 0 ? 'value-positive' : 'value-negative') : ''}`}>{model.n ? formatYen(model.profit) : '計測前'}</strong>
            <Direction model={model} period={period} />
          </div>
          <div className="model-card-metrics">
            <div><span>ROI</span><strong className={model.roi >= 100 ? 'value-positive' : ''}>{formatPercent(model.roi)}</strong></div>
            <div><span>的中率</span><strong>{formatPercent(model.hit_rate)}</strong><small>{model.hits}/{model.n}</small></div>
            <div><span>最大損失幅</span><strong className={model.n ? 'value-negative' : ''}>{model.n ? formatYen(model.max_drawdown, false) : '—'}</strong></div>
          </div>
        </article>)}
      </div>
    </section>

    <section className="comparison-chart-card">
      <div className="simple-section-heading chart-heading">
        <div><h3>{chart.title}</h3><p>{chart.description}</p></div>
        <div className="simple-segmented">
          <button className={chartMode === 'profit' ? 'active' : ''} onClick={() => setChartMode('profit')}>累積収支</button>
          <button className={chartMode === 'rollingRoi' ? 'active' : ''} onClick={() => setChartMode('rollingRoi')}>7日移動ROI</button>
          <button className={chartMode === 'dailyProfit' ? 'active' : ''} onClick={() => setChartMode('dailyProfit')}>日別収支</button>
          <button className={chartMode === 'drawdown' ? 'active' : ''} onClick={() => setChartMode('drawdown')}>損失幅</button>
        </div>
      </div>
      <label className={`chart-model-filter ${isCompact || chartMode === 'dailyProfit' ? 'visible' : ''}`}>
        <span>グラフに表示するモデル</span>
        <select value={mobileModel} onChange={event => setMobileModel(event.target.value)}>
          {chartModels.map(model => <option key={model.key} value={model.key}>{model.short}</option>)}
        </select>
      </label>
      {current.trend.length ? <ResponsiveContainer width="100%" height={isCompact ? 280 : 360}>
        <ComposedChart data={current.trend} margin={{ top: 12, right: isCompact ? 2 : 18, left: isCompact ? -16 : 12, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 5" stroke="#e5e7eb" vertical={false} />
          <XAxis dataKey="label" stroke="#6b7280" fontSize={11} tickLine={false} axisLine={false} minTickGap={26} />
          <YAxis stroke="#6b7280" fontSize={11} tickLine={false} axisLine={false} width={62} tickFormatter={value => chartIsPercent ? `${value}%` : `${Math.round(value / 1000)}千`} />
          <Tooltip contentStyle={{ background: '#fff', border: '1px solid #d1d5db', borderRadius: 8, color: '#111827' }} formatter={(value, name) => [chartIsPercent ? formatPercent(value) : formatYen(value), name]} />
          <Legend wrapperStyle={{ fontSize: 12, paddingTop: 10 }} />
          <ReferenceLine y={chart.reference} stroke="#9ca3af" strokeDasharray="5 5" />
          {visibleChartModels.map(model => chartMode === 'dailyProfit'
            ? <Bar key={model.key} dataKey={`${chart.prefix}${model.key}`} name={model.short} fill={model.color} radius={[3, 3, 0, 0]} maxBarSize={34} />
            : <Line
              key={model.key}
              type="monotone"
              dataKey={`${chart.prefix}${model.key}`}
              name={model.short}
              stroke={model.color}
              strokeWidth={model.key === 'combined' ? 3.5 : 1.8}
              strokeOpacity={model.key === 'combined' ? 1 : 0.78}
              dot={false}
              connectNulls={false}
            />)}
        </ComposedChart>
      </ResponsiveContainer> : <div className="comparison-empty">この期間の確定結果はまだありません。</div>}
    </section>
    {/* Jev組み合わせ比較とCLVは「実験」タブ（Experiments.jsx）へ移動（2026-10-17） */}
  </main>;
};

export default ModelDashboard;
