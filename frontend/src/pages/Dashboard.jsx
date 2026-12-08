import { useState, useEffect } from 'react'
import axios from 'axios'
import { API_BASE } from '../config'
import {
  PieChart, Pie, Cell, Tooltip, ResponsiveContainer, Legend,
  AreaChart, Area, Line, XAxis, YAxis, CartesianGrid, BarChart, Bar
} from 'recharts'
import {
  Shield, Activity, Calendar, Plus, ArrowRightLeft,
  HelpCircle, Info, TrendingUp, AlertTriangle
} from 'lucide-react'

// --- CONSTANTS ---
const COLORS = [
  '#3b82f6', '#ef4444', '#10b981', '#f59e0b', '#8b5cf6', '#ec4899',
  '#06b6d4', '#f97316', '#6366f1', '#84cc16', '#14b8a6'
];

const SECTOR_MAP = {
  'SPY': 'US Equities',
  'EFA': 'Int\'l Developed Equities',
  'EEM': 'Emerging Markets',
  'VNQ': 'US Real Estate (REITs)',
  'IEF': '7-10y US Treasuries',
  'TLT': '20+y US Treasuries',
  'TIP': 'US TIPS (Inflation)',
  'GLD': 'Gold',
  'DBC': 'Broad Commodities',
};

const TEMPLATES = {
  us_growth: { name: "US Equity Outperformance", views: [{ ticker: 'SPY', value: 0.10, confidence: 0.70 }, { ticker: 'VNQ', value: 0.06, confidence: 0.55 }] },
  inflation: { name: "Inflation Hedge", views: [{ ticker: 'GLD', value: 0.10, confidence: 0.70 }, { ticker: 'DBC', value: 0.10, confidence: 0.65 }, { ticker: 'TIP', value: 0.05, confidence: 0.60 }] },
  recession: { name: "Flight to Safety", views: [{ ticker: 'TLT', value: 0.10, confidence: 0.75 }, { ticker: 'IEF', value: 0.06, confidence: 0.70 }, { ticker: 'GLD', value: 0.06, confidence: 0.60 }] }
};

export default function Dashboard() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [targetDate, setTargetDate] = useState("");
  const [scenarioViews, setScenarioViews] = useState([]);
  const [mcData, setMcData] = useState(null);
  const [activeTab, setActiveTab] = useState("simple");
  const [newView, setNewView] = useState({ ticker: 'SPY', value: 0.05, confidence: 0.50 });
  const [pairView, setPairView] = useState({ assetA: 'GLD', assetB: 'TLT', diff: 0.05, confidence: 0.50 });
  const [error, setError] = useState(null);
  const [mcLoading, setMcLoading] = useState(false);

  const today = new Date().toISOString().split("T")[0];

  const runScenario = () => {
    const payload = { views: scenarioViews, date: targetDate || null };
    setLoading(true);
    setError(null);
    axios.post(`${API_BASE}/recommendation/scenario`, payload)
      .then(res => { setData(res.data); setLoading(false); setMcData(null); })
      .catch(err => {
        console.error(err);
        setLoading(false);
        setError("Could not reach the engine. The server may be waking up from sleep (cold start can take ~60s). Please retry in a moment.");
      });
  };

  useEffect(() => {
    axios.post(`${API_BASE}/recommendation/scenario`, { views: [], date: null })
      .then(res => { setData(res.data); setLoading(false); setMcData(null); })
      .catch(err => {
        console.error(err);
        setLoading(false);
        setError("Could not reach the engine. The server may be waking up from sleep (cold start can take ~60s). Please retry in a moment.");
      });
  }, []);

  const runMonteCarlo = () => {
    if (!data) return;
    setMcLoading(true);
    const mu = data.metrics.invested_expected_return ?? data.metrics.expected_return;
    const sigma = data.metrics.invested_volatility ?? data.metrics.volatility;
    axios.post(`${API_BASE}/simulation/monte_carlo`, {
      mu,
      sigma,
      days: 252
    }).then(res => {
      // Merge sample paths into the main data array for Recharts
      const points = res.data.days.map((day, i) => {
        let point = {
          day,
          p05: res.data.p05[i],
          p25: res.data.p25[i],
          p50: res.data.p50[i],
          p75: res.data.p75[i],
          p95: res.data.p95[i],
        };
        // Add individual sample lines
        if (res.data.sample_paths) {
            res.data.sample_paths.forEach((path, idx) => {
                point[`sim${idx}`] = path[i];
            });
        }
        return point;
      });

      setMcData({
        points: points,
        final_median: res.data.p50[res.data.p50.length - 1],
        final_low: res.data.p05[res.data.p05.length - 1],
        final_high: res.data.p95[res.data.p95.length - 1],
        count: res.data.simulation_count || 5000
      });
      setMcLoading(false);
    }).catch(err => {
      console.error(err);
      setMcLoading(false);
    });
  };

  // Handlers
  const addSimpleView = () => setScenarioViews([...scenarioViews, { ...newView }]);
  // A pair is one genuine Black-Litterman relative view: A beats B by `diff`.
  const addPairView = () => {
    if (pairView.assetA === pairView.assetB) return;
    setScenarioViews([...scenarioViews, { ticker: pairView.assetA, versus: pairView.assetB, value: pairView.diff, confidence: pairView.confidence }]);
  };
  const applyTemplate = (key) => key && setScenarioViews([...TEMPLATES[key].views]);
  const removeView = (i) => { const u = [...scenarioViews]; u.splice(i, 1); setScenarioViews(u); };

  if (error && !data) return (
    <div className="flex flex-col items-center justify-center h-screen text-center px-6">
      <AlertTriangle className="text-red-400 mb-4" size={40} />
      <p className="text-slate-300 max-w-md mb-6">{error}</p>
      <button onClick={runScenario} className="bg-blue-600 hover:bg-blue-500 px-6 py-2 rounded-md text-white font-bold transition">Retry</button>
    </div>
  );

  if (loading || !data) return <div className="flex items-center justify-center h-screen text-blue-400 font-mono animate-pulse">Calibrating defensive allocation...</div>;

  const sortedSectors = Object.entries(data.weights).sort((a, b) => b[1] - a[1]);
  const chartData = sortedSectors.filter(([, v]) => v > 0.001).map(([n, v]) => ({ name: n, fullName: SECTOR_MAP[n], value: v }));

  const legendData = Object.keys(SECTOR_MAP).map(ticker => ({
    ticker,
    name: SECTOR_MAP[ticker],
    weight: data.weights[ticker] || 0
  })).sort((a, b) => b.weight - a.weight);

  const sharpe = ((data.metrics.expected_return - data.metrics.risk_free) / (data.metrics.volatility + 0.0001)).toFixed(2);

  const tiltData = data.equilibrium_weights
    ? Object.keys(SECTOR_MAP).map(t => ({
        name: t,
        Market: +((data.equilibrium_weights[t] || 0) * 100).toFixed(1),
        Model: +((data.weights[t] || 0) * 100).toFixed(1),
      }))
    : [];
  const modelViews = (data.views || []).filter(v => v.source === 'model');

  const erData = data.expected_returns
    ? Object.keys(SECTOR_MAP).map(t => ({
        name: t,
        Prior: +((data.expected_returns.prior[t] || 0) * 100).toFixed(2),
        Posterior: +((data.expected_returns.posterior[t] || 0) * 100).toFixed(2),
      }))
    : [];

  return (
    <div className="space-y-8 animate-fade-in pb-12">

        {/* HEADER */}
        <header className="flex flex-col md:flex-row justify-between items-start md:items-center border-b border-slate-800 pb-6">
          <div>
            <h1 className="text-3xl md:text-4xl font-extrabold text-white">Defensive <span className="text-blue-500">Allocation</span></h1>
            <p className="text-slate-500 mt-1 font-mono text-sm uppercase tracking-wider">Regime: {data.regime.volatility}</p>
          </div>
          <div className="flex items-center gap-3 bg-slate-800 p-2 pl-4 rounded-lg border border-slate-700 mt-4 md:mt-0 shadow-lg">
             <div className="flex flex-col">
               <label className="text-[10px] text-slate-400 font-bold uppercase">Time Machine</label>
               <input type="date" className="bg-transparent text-white font-mono text-sm outline-none cursor-pointer"
                 value={targetDate} onChange={(e) => setTargetDate(e.target.value)} max={today} />
             </div>
             <button onClick={runScenario} className="bg-blue-600 p-2 rounded-md hover:bg-blue-500 transition"><Calendar size={18} /></button>
          </div>
        </header>

        {/* AI SUMMARY + INPUT WARNINGS */}
        {data.summary && (
          <div className="bg-slate-800/60 border border-slate-700 rounded-xl p-4 flex items-start gap-3">
            <Info size={18} className="text-blue-400 shrink-0 mt-0.5" />
            <p className="text-sm text-slate-300 leading-relaxed">{data.summary}</p>
          </div>
        )}
        {data.warnings && data.warnings.length > 0 && (
          <div className="bg-amber-500/10 border border-amber-500/30 rounded-xl p-4 space-y-1">
            <div className="flex items-center gap-2 text-amber-400 text-xs font-bold uppercase">
              <AlertTriangle size={14} /> Input adjustments
            </div>
            <ul className="text-xs text-amber-200/90 list-disc list-inside space-y-0.5">
              {data.warnings.map((w, idx) => <li key={idx}>{w}</li>)}
            </ul>
          </div>
        )}

        {/* DEFENSIVE EXPOSURE */}
        {data.exposure && (
          <div className="bg-slate-800 border border-slate-700 rounded-xl p-5">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2">
                <Shield size={18} className="text-blue-400" />
                <h3 className="text-sm font-bold text-white uppercase tracking-wider">Defensive Exposure</h3>
              </div>
              <p className="text-xs text-slate-400">
                {data.exposure.invested >= 0.99
                  ? "Calm regime - fully invested"
                  : "Risk elevated - holding cash for protection"}
              </p>
            </div>
            <div className="flex h-7 w-full overflow-hidden rounded-md bg-slate-900 border border-slate-700">
              <div className="bg-blue-600 flex items-center justify-center text-xs font-bold text-white transition-all"
                   style={ { width: `${Math.max(data.exposure.invested * 100, 6)}%` } }>
                {(data.exposure.invested * 100).toFixed(0)}%
              </div>
              {data.exposure.cash > 0.001 && (
                <div className="bg-slate-600 flex items-center justify-center text-xs font-bold text-slate-200 transition-all"
                     style={ { width: `${data.exposure.cash * 100}%` } }>
                  {(data.exposure.cash * 100).toFixed(0)}%
                </div>
              )}
            </div>
            <div className="flex justify-between mt-2 text-[11px] uppercase font-bold tracking-wider">
              <span className="text-blue-400">Invested in multi-asset ETFs</span>
              <span className="text-slate-400">Cash buffer</span>
            </div>
            {data.live && (
              <div className="mt-4 pt-4 border-t border-slate-700 text-xs text-slate-400 space-y-2">
                <p>
                  <span className="font-bold text-slate-300">Live portfolio</span> (what the tracked strategy holds; the
                  tactical ETFs rebalance monthly (month-end), the core SPY sleeve resizes only outside a 5-pt vol band, and trades execute next-close):
                  last rebalance <span className="font-mono text-slate-300">{data.live.last_rebalance || 'n/a'}</span>,
                  next in about <span className="font-mono text-slate-300">{data.live.next_rebalance_in_days}</span> trading days.
                </p>
                <p className="font-mono text-slate-300">
                  {Object.entries(data.live.held_weights).sort((a, b) => b[1] - a[1]).filter(([, w]) => w > 0.005)
                    .map(([t, w]) => `${t} ${(w * 100).toFixed(0)}%`).join(' · ')}
                </p>
                <p>The weights below are today&apos;s optimum{scenarioViews.length ? ' with your views' : ''}; the live portfolio moves to the model&apos;s optimum only on rebalance dates.</p>
              </div>
            )}
          </div>
        )}

        {/* TOP ROW */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          {/* KPI */}
          <div className="space-y-4">
             <div className="bg-slate-800 p-4 rounded-xl border border-slate-700 flex justify-between items-center">
                <div>
                  <p className="text-slate-400 text-[10px] uppercase font-bold">Model Date</p>
                  <p className="text-xl font-mono font-bold text-white">{data.date}</p>
                </div>
                <Calendar className="text-slate-500" size={24} />
             </div>
             <div className="grid grid-cols-2 gap-4">
               <div className="bg-slate-800 p-4 rounded-xl border border-slate-700">
                  <p className="text-slate-400 text-[10px] uppercase font-bold">Exp. Return</p>
                  <p className="text-2xl font-mono font-bold text-green-400">{(data.metrics.expected_return * 100).toFixed(1)}%</p>
               </div>
               <div className="bg-slate-800 p-4 rounded-xl border border-slate-700">
                  <p className="text-slate-400 text-[10px] uppercase font-bold">Volatility</p>
                  <p className="text-2xl font-mono font-bold text-orange-400">{(data.metrics.volatility * 100).toFixed(1)}%</p>
               </div>
               <div className="bg-slate-800 p-4 rounded-xl border border-slate-700">
                  <p className="text-slate-400 text-[10px] uppercase font-bold">Exp. Sharpe</p>
                  <p className="text-2xl font-mono font-bold text-blue-400">{sharpe}</p>
               </div>
               <div className="bg-slate-800 p-4 rounded-xl border border-slate-700">
                  <p className="text-slate-400 text-[10px] uppercase font-bold">Risk Level</p>
                  <p className="text-xl font-bold text-white uppercase">{data.metrics.volatility > 0.18 ? "High" : "Moderate"}</p>
               </div>
             </div>
             {/* SECTOR LIST */}
             <div className="bg-slate-800 p-4 rounded-xl border border-slate-700 max-h-[220px] overflow-y-auto">
               <h4 className="text-xs font-bold text-slate-400 uppercase mb-3">Full Sector Breakdown</h4>
               <div className="space-y-2">
                 {legendData.map((item, idx) => (
                   <div key={item.ticker} className="flex justify-between items-center text-sm hover:bg-slate-700/30 p-1 rounded">
                     <div className="flex items-center gap-2">
                       <div className="w-2 h-2 rounded-full" style={ { backgroundColor: item.weight > 0 ? COLORS[idx % COLORS.length] : '#334155' } }></div>
                       <span className={item.weight > 0 ? "text-white font-medium" : "text-slate-500"}>{item.ticker}</span>
                       <span className="text-xs text-slate-500 hidden xl:block truncate max-w-[80px]">- {item.name}</span>
                     </div>
                     <span className={`font-mono ${item.weight > 0 ? "text-white" : "text-slate-600"}`}>{(item.weight * 100).toFixed(1)}%</span>
                   </div>
                 ))}
               </div>
             </div>
          </div>

          {/* PIE CHART */}
          <div className="lg:col-span-2 bg-slate-800 p-6 rounded-xl border border-slate-700 min-h-[400px]">
            <h2 className="text-sm font-bold text-slate-300 uppercase tracking-wide mb-4">Optimal Allocation</h2>
            <ResponsiveContainer width="100%" height={350}>
              <PieChart>
                <Pie
                  data={chartData} cx="50%" cy="50%" innerRadius={80} outerRadius={120} paddingAngle={4} dataKey="value" stroke="none"
                  label={({ cx, cy, midAngle, outerRadius, percent, index }) => {
                    const RADIAN = Math.PI / 180;
                    const radius = outerRadius * 1.25;
                    const x = cx + radius * Math.cos(-midAngle * RADIAN);
                    const y = cy + radius * Math.sin(-midAngle * RADIAN);
                    return (
                      <text x={x} y={y} fill="white" textAnchor={x > cx ? 'start' : 'end'} dominantBaseline="central" fontSize={11} fontWeight="bold">
                        {chartData[index].name} {(percent * 100).toFixed(0)}%
                      </text>
                    );
                  }}
                >
                  {chartData.map((entry, index) => <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />)}
                </Pie>
                <Tooltip contentStyle={ { backgroundColor: '#0f172a', borderColor: '#334155', borderRadius: '8px', color: '#fff' } } formatter={(val, name, props) => [`${(val*100).toFixed(1)}%`, props.payload.fullName]} />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* BOTTOM ROW */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">

            {/* STRATEGY BUILDER */}
            <div className="bg-slate-800 p-6 rounded-xl border border-slate-700 flex flex-col">
               <div className="flex justify-between items-center mb-6">
                  <h3 className="font-bold text-white flex items-center gap-2"><Activity size={20} className="text-purple-400"/> Strategy Overlay</h3>
                  <div className="flex bg-slate-900 rounded p-1">
                    {['simple', 'pair', 'template'].map(t => (
                      <button key={t} onClick={() => setActiveTab(t)} className={`px-3 py-1 text-xs uppercase font-bold rounded ${activeTab === t ? 'bg-slate-700 text-white' : 'text-slate-500 hover:text-slate-300'}`}>{t}</button>
                    ))}
                  </div>
               </div>

               {/* VIEW INPUTS */}
               {activeTab === 'simple' && (
                 <div className="bg-slate-900/50 p-4 rounded-lg border border-slate-700/50 mb-4">
                    <div className="grid grid-cols-12 gap-3 items-end">
                       <div className="col-span-3">
                         <label className="text-[10px] text-slate-400 uppercase font-bold mb-1 block">Ticker</label>
                         <select className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={newView.ticker} onChange={e => setNewView({...newView, ticker: e.target.value})}>
                           {Object.keys(SECTOR_MAP).map(t => <option key={t}>{t}</option>)}
                         </select>
                       </div>
                       <div className="col-span-4">
                         <label className="text-[10px] text-slate-400 uppercase font-bold mb-1 flex items-center gap-1">
                           Excess Return <span title="Outperformance (0.05 = 5%)" className="cursor-help"><HelpCircle size={10} /></span>
                         </label>
                         <input type="number" step="0.01" className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={newView.value} onChange={e => setNewView({...newView, value: (parseFloat(e.target.value) || 0)})}/>
                       </div>
                       <div className="col-span-3">
                         <label className="text-[10px] text-slate-400 uppercase font-bold mb-1 flex items-center gap-1">
                           Confidence <span title="Certainty (0.1-1.0)" className="cursor-help"><HelpCircle size={10} /></span>
                         </label>
                         <input type="number" step="0.1" className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={newView.confidence} onChange={e => setNewView({...newView, confidence: (parseFloat(e.target.value) || 0)})}/>
                       </div>
                       <div className="col-span-2">
                         <button onClick={addSimpleView} className="w-full bg-blue-600 text-white p-2 rounded h-[38px] flex items-center justify-center hover:bg-blue-500 transition"><Plus size={16}/></button>
                       </div>
                    </div>
                 </div>
               )}

               {activeTab === 'pair' && (
                 <div className="bg-slate-900/50 p-4 rounded-lg border border-slate-700/50 mb-4">
                    <p className="text-xs text-slate-400 mb-2 flex items-center gap-2"><ArrowRightLeft size={12}/> Asset A outperforms Asset B</p>
                    <div className="grid grid-cols-12 gap-2 items-end">
                       <div className="col-span-3"><select className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={pairView.assetA} onChange={e => setPairView({...pairView, assetA: e.target.value})}>{Object.keys(SECTOR_MAP).map(t => <option key={t}>{t}</option>)}</select></div>
                       <div className="col-span-3"><select className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={pairView.assetB} onChange={e => setPairView({...pairView, assetB: e.target.value})}>{Object.keys(SECTOR_MAP).map(t => <option key={t}>{t}</option>)}</select></div>
                       <div className="col-span-3"><input type="number" step="0.01" className="w-full bg-slate-900 border border-slate-600 rounded p-2 text-sm text-white" value={pairView.diff} onChange={e => setPairView({...pairView, diff: (parseFloat(e.target.value) || 0)})}/></div>
                       <div className="col-span-3"><button onClick={addPairView} className="w-full bg-purple-600 text-white p-2 rounded text-xs font-bold hover:bg-purple-500 transition h-[38px]">Add Pair</button></div>
                    </div>
                 </div>
               )}

               {activeTab === 'template' && (
                 <div className="bg-slate-900/50 p-4 rounded-lg border border-slate-700/50 mb-4 flex gap-2 flex-wrap">
                   {Object.entries(TEMPLATES).map(([key, t]) => (
                     <button key={key} onClick={() => applyTemplate(key)} className="bg-slate-800 border border-slate-600 px-3 py-2 rounded text-xs text-white hover:bg-slate-700 transition">{t.name}</button>
                   ))}
                 </div>
               )}

               <div className="flex-1 bg-slate-900 rounded-lg p-3 overflow-y-auto border border-slate-800 space-y-2 mb-4">
                 {scenarioViews.length === 0 ? <p className="text-slate-600 text-xs italic text-center mt-4">No active views defined.</p> :
                   scenarioViews.map((v, i) => (
                     <div key={i} className="flex justify-between items-center bg-slate-800 p-2 rounded text-xs border border-slate-700">
                       <div className="flex gap-2"><span className="text-blue-400 font-bold">{v.ticker}{v.versus ? ` vs ${v.versus}` : ''}</span> <span className="text-slate-300">{v.value > 0 ? '+' : ''}{(v.value*100).toFixed(0)}%</span> <span className="text-slate-500">({v.confidence})</span></div>
                       <button onClick={() => removeView(i)} className="text-slate-500 hover:text-red-400">×</button>
                     </div>
                   ))
                 }
               </div>

               <div className="flex gap-3 mt-auto">
                 <button onClick={runScenario} className="flex-1 bg-slate-700 hover:bg-slate-600 py-3 rounded font-bold text-sm text-white transition">Update Allocation</button>
                 <button onClick={runMonteCarlo} disabled={mcLoading} className="flex-1 bg-gradient-to-r from-green-600 to-teal-600 hover:from-green-500 hover:to-teal-500 py-3 rounded font-bold text-sm text-white transition shadow-lg shadow-green-900/20 disabled:opacity-60">{mcLoading ? "Running..." : "Run Monte Carlo"}</button>
               </div>
            </div>

            {/* MONTE CARLO CHART */}
            <div className="bg-slate-800 p-6 rounded-xl border border-slate-700 flex flex-col">
               <div className="flex justify-between items-center mb-4">
                 <h3 className="font-bold text-white text-sm uppercase tracking-wide">Future Projection (1 Year)</h3>
                 {mcData && <span className="text-[10px] text-slate-500 bg-slate-900 px-2 py-1 rounded border border-slate-700">{mcData.count.toLocaleString()} Sims</span>}
               </div>

               <div className="flex-1 min-h-[200px]">
                 {!mcData ? (
                   <div className="h-full flex flex-col items-center justify-center text-slate-600">
                     <Activity size={32} className="mb-2 opacity-20" />
                     <p className="text-xs">Click "Run Monte Carlo" to see the future.</p>
                   </div>
                 ) : (
                   <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={mcData.points}>
                        <defs>
                          <linearGradient id="colorMid" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#2dd4bf" stopOpacity={0.3}/>
                            <stop offset="95%" stopColor="#2dd4bf" stopOpacity={0}/>
                          </linearGradient>
                        </defs>
                        <XAxis hide />
                        <YAxis domain={['auto','auto']} width={35} tick={ { fill:'#64748b', fontSize:10 } } tickFormatter={(v)=>`$${v.toFixed(0)}`} />
                        <Tooltip contentStyle={ { backgroundColor:'#0f172a', borderColor:'#334155' } } formatter={(v)=>`$${v.toFixed(0)}`} labelFormatter={() => ''} />

                        {/* Outer Cone (5th - 95th) */}
                        <Area type="monotone" dataKey="p95" stroke="none" fill="#1e293b" fillOpacity={0.5} />
                        <Area type="monotone" dataKey="p05" stroke="none" fill="#0f172a" fillOpacity={1.0} /> {/* Cutout for cone effect */}

                        {/* Inner Cone (25th - 75th) */}
                        <Area type="monotone" dataKey="p75" stroke="none" fill="#3b82f6" fillOpacity={0.15} />
                        <Area type="monotone" dataKey="p25" stroke="none" fill="#0f172a" fillOpacity={1.0} /> {/* Cutout */}

                        {/* Median Line */}
                        <Area type="monotone" dataKey="p50" stroke="#2dd4bf" strokeWidth={2} fill="none" />

                        {/* Sample Paths (Spaghetti Lines) */}
                        <Line type="monotone" dataKey="sim0" stroke="#64748b" strokeWidth={1} dot={false} strokeOpacity={0.4} />
                        <Line type="monotone" dataKey="sim1" stroke="#64748b" strokeWidth={1} dot={false} strokeOpacity={0.4} />
                        <Line type="monotone" dataKey="sim2" stroke="#64748b" strokeWidth={1} dot={false} strokeOpacity={0.4} />
                      </AreaChart>
                   </ResponsiveContainer>
                 )}
               </div>

               {mcData && (
                 <div className="mt-4 bg-slate-900/50 p-4 rounded-lg border border-slate-700/50 text-xs text-slate-400 space-y-2">
                   <div className="flex items-start gap-2 border-b border-slate-700 pb-2 mb-2">
                     <Info size={14} className="text-blue-400 shrink-0 mt-0.5" />
                     <p>
                       <strong>How to read this:</strong> We ran {mcData.count.toLocaleString()} simulations
                       {data.exposure ? ` at the current ${(data.exposure.invested * 100).toFixed(0)}% invested / ${(data.exposure.cash * 100).toFixed(0)}% cash mix` : ''}.
                       The dark cone is the 90% probability range. The inner blue cone is the likely (50%) range.
                       Thin lines are random possible futures.
                     </p>
                   </div>
                   <div className="grid grid-cols-3 gap-2 text-center">
                      <div className="bg-slate-800 p-2 rounded">
                        <span className="block text-slate-500 text-[10px]">Unlucky</span>
                        <span className="text-red-400 font-bold">${mcData.final_low.toFixed(0)}</span>
                      </div>
                      <div className="bg-slate-800 p-2 rounded border border-blue-500/30">
                        <span className="block text-slate-500 text-[10px]">Expected</span>
                        <span className="text-green-400 font-bold">${mcData.final_median.toFixed(0)}</span>
                      </div>
                      <div className="bg-slate-800 p-2 rounded">
                        <span className="block text-slate-500 text-[10px]">Lucky</span>
                        <span className="text-blue-400 font-bold">${mcData.final_high.toFixed(0)}</span>
                      </div>
                   </div>
                 </div>
               )}
            </div>
        </div>

        {/* EQUILIBRIUM VS RECOMMENDED + ACTIVE VIEWS */}
        {tiltData.length > 0 && (
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div className="lg:col-span-2 bg-slate-800 p-6 rounded-xl border border-slate-700">
              <h2 className="text-sm font-bold text-slate-300 uppercase tracking-wide mb-1">Market Equilibrium vs Recommended</h2>
              <p className="text-xs text-slate-500 mb-4">The grey bars are the S&amp;P 500&apos;s own sector weights (the Black-Litterman prior). The blue bars are where the views moved them (%).</p>
              <ResponsiveContainer width="100%" height={280}>
                <BarChart data={tiltData} margin={ { top: 10, right: 10, left: -10, bottom: 0 } }>
                  <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
                  <XAxis dataKey="name" stroke="#94a3b8" fontSize={11} />
                  <YAxis stroke="#94a3b8" fontSize={11} tickFormatter={(v)=>`${v}%`} />
                  <Tooltip contentStyle={ { backgroundColor:'#0f172a', borderColor:'#334155', borderRadius:'8px', color:'#fff' } } formatter={(v)=>`${v}%`} />
                  <Legend />
                  <Bar dataKey="Market" fill="#64748b" radius={[3,3,0,0]} />
                  <Bar dataKey="Model" fill="#3b82f6" radius={[3,3,0,0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div className="bg-slate-800 p-6 rounded-xl border border-slate-700">
              <h2 className="text-sm font-bold text-slate-300 uppercase tracking-wide mb-1">Model Views</h2>
              <p className="text-xs text-slate-500 mb-4">Relative views fed into Black-Litterman. Confidence sets how far they pull the portfolio away from the market.</p>
              <div className="space-y-3">
                {modelViews.length === 0 && <p className="text-xs text-slate-500 italic">No model views at this date.</p>}
                {modelViews.map((v, i) => (
                  <div key={i} className="bg-slate-900/60 border border-slate-700 rounded-lg p-3 text-xs space-y-1">
                    <p className="text-white font-medium">{v.description}</p>
                    <p className="text-slate-400">
                      Expected spread {(v.expected_spread * 100).toFixed(1)}% vs {(v.equilibrium_spread * 100).toFixed(1)}% at equilibrium
                    </p>
                    <p className="text-slate-400">
                      Confidence <span className="text-blue-400 font-bold">{(v.confidence * 100).toFixed(0)}%</span>
                      {v.ml_probability != null && <> &middot; ML: {(v.ml_probability * 100).toFixed(0)}% chance this view pays off</>}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* PRIOR VS POSTERIOR EXPECTED RETURNS */}
        {erData.length > 0 && (
          <div className="bg-slate-800 p-6 rounded-xl border border-slate-700">
            <h2 className="text-sm font-bold text-slate-300 uppercase tracking-wide mb-1">Prior vs Posterior Expected Returns</h2>
            <p className="text-xs text-slate-500 mb-4">How your views shifted the market-implied (prior) returns into the model's posterior view, by sector (annualized %).</p>
            <ResponsiveContainer width="100%" height={300}>
              <BarChart data={erData} margin={ { top: 10, right: 10, left: -10, bottom: 0 } }>
                <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
                <XAxis dataKey="name" stroke="#94a3b8" fontSize={11} />
                <YAxis stroke="#94a3b8" fontSize={11} tickFormatter={(v)=>`${v}%`} />
                <Tooltip contentStyle={ { backgroundColor:'#0f172a', borderColor:'#334155', borderRadius:'8px', color:'#fff' } } formatter={(v)=>`${v}%`} />
                <Legend />
                <Bar dataKey="Prior" fill="#64748b" radius={[3,3,0,0]} />
                <Bar dataKey="Posterior" fill="#3b82f6" radius={[3,3,0,0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
    </div>
  )

}
