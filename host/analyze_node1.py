"""Statistical analysis of the ESP32_INT_DET Wi-Fi/ICMP communication test log.

Input : ESP32_INT_DET/logs/node1.csv  (produced by ESP32_INT_DET/host/wifi_monitor.py)
Output: console + ESP32_INT_DET/build/wifi_node1_analysis/ (report and figure)

Column semantics (from wifi_monitor.py):
  pc_local/pc_utc/pc_unix_s : wall-clock stamp with millisecond resolution
  pc_monotonic_s            : time.monotonic() - start, the true sample clock
  target                    : ping destination
  seq                       : 0-based attempt counter (one row per attempt)
  ok                        : 1 = ICMP echo returned, 0 = timeout
  rtt_ms                    : blank on timeout; else ping-reported RTT (1 ms resolution)
  window_tx/window_rx/loss/avg : RUNNING 1 s window, reset every second
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT / "build" / "wifi_node1_analysis"
OUTPUT.mkdir(parents=True, exist_ok=True)
CSV = PROJECT / "logs" / "node1.csv"
assert CSV.exists(), f"missing {CSV}"

df = pd.read_csv(CSV)
df.columns = [c.strip().lstrip("\ufeff") for c in df.columns]

# ---- typing -----------------------------------------------------------------
df["ok"] = df["ok"].astype(int)
df["rtt_ms"] = pd.to_numeric(df["rtt_ms"], errors="coerce")
df["pc_local"] = pd.to_datetime(df["pc_local"], format="ISO8601", utc=True)
for c in ("pc_monotonic_s", "pc_unix_s", "window_tx", "window_rx",
          "window_loss_pct", "window_avg_ms"):
    df[c] = pd.to_numeric(df[c], errors="coerce")

n = len(df)
ok = df[df["ok"] == 1]
rtt = ok["rtt_ms"].dropna().to_numpy(float)

out: list[str] = []


def p(line: str = "") -> None:
    print(line)
    out.append(line)


def stat_block(name: str, v: np.ndarray) -> None:
    q = np.percentile(v, [1, 5, 25, 50, 75, 90, 95, 99])
    p(f"  {name}")
    p(f"    n={v.size}  mean={v.mean():.3f}  std={v.std(ddof=1):.3f}  "
      f"var={v.var(ddof=1):.3f}  CV={v.std(ddof=1)/v.mean()*100:.2f}%")
    p(f"    min={v.min():.1f}  p1={q[0]:.1f}  p5={q[1]:.1f}  p25={q[2]:.1f}  "
      f"p50={q[3]:.1f}  p75={q[4]:.1f}  p90={q[5]:.1f}  p95={q[6]:.1f}  "
      f"p99={q[7]:.1f}  max={v.max():.1f}")
    p(f"    IQR={q[4]-q[2]:.1f}  MAD={np.median(np.abs(v-np.median(v))):.1f}  "
      f"skew={pd.Series(v).skew():.3f}  kurtosis(excess)={pd.Series(v).kurtosis():.3f}")


# ---- 1. basic facts ---------------------------------------------------------
t0, t1 = df["pc_local"].iloc[0], df["pc_local"].iloc[-1]
span_s = df["pc_monotonic_s"].iloc[-1] - df["pc_monotonic_s"].iloc[0]
wall_span = (t1 - t0).total_seconds()

p("=" * 78)
p("ESP32_INT_DET Wi-Fi / ICMP communication test - statistical summary")
p("=" * 78)
p(f"file        : {CSV}")
p(f"attempts    : {n}   (seq {int(df['seq'].min())}..{int(df['seq'].max())}, "
  f"contiguous={bool((df['seq'].diff().dropna() == 1).all())})")
p(f"target      : {', '.join(sorted(df['target'].unique()))}")
p(f"start       : {t0.isoformat()}")
p(f"end         : {t1.isoformat()}")
p(f"duration    : {span_s:.3f} s (monotonic) / {wall_span:.3f} s (wall)  "
  f"[diff {wall_span-span_s:+.3f} s]")
p(f"rate        : {n/span_s:.2f} attempts/s  -> interval "
  f"{span_s/(n-1)*1000:.1f} ms/sample")

# ---- 2. reliability ---------------------------------------------------------
sent, recv = n, len(ok)
loss = sent - recv
p("")
p("-" * 78)
p("2. RELIABILITY (packet loss)")
p("-" * 78)
p(f"  ICMP echo sent     : {sent}")
p(f"  ICMP echo received : {recv}")
p(f"  lost (timeout)     : {loss}   -> overall loss = {loss/sent*100:.3f}%")

# consecutive-loss run analysis
flags = df["ok"].to_numpy()
runs, cur = [], 0
for f in flags:
    if f == 0:
        cur += 1
    elif cur:
        runs.append(cur)
        cur = 0
if cur:
    runs.append(cur)
runs = np.array(runs) if runs else np.array([0])
p(f"  loss runs          : {len(runs) if runs.any() else 0}  "
  f"max consecutive loss = {runs.max()} sample(s)")
if runs.any():
    p(f"  run lengths       : {dict(zip(*np.unique(runs, return_counts=True)))}")
    p(f"  MTBF (samples/loss) = {sent/max(1, loss):.1f}  "
      f"(~{span_s/max(1,loss):.1f} s between losses)")
# longest healthy streak
streak = best = 0
for f in flags:
    streak = streak + 1 if f else 0
    best = max(best, streak)

# ---- 3. latency -------------------------------------------------------------
p("")
p("-" * 78)
p("3. LATENCY (ICMP RTT, ms) - successful samples only")
p("-" * 78)
stat_block("RTT", rtt)
p("")
p("  percentile fine grid:")
for pcv in (5, 10, 25, 50, 75, 80, 85, 90, 95, 97.5, 99, 99.5, 99.9):
    p(f"    p{pcv:<5} = {np.percentile(rtt, pcv):6.2f} ms")
p("")
p(f"  mean +- 1 sigma   : [{(rtt.mean()-rtt.std(ddof=1)):.2f}, "
  f"{(rtt.mean()+rtt.std(ddof=1)):.2f}] ms")
p(f"  mean +- 2 sigma   : [{(rtt.mean()-2*rtt.std(ddof=1)):.2f}, "
  f"{(rtt.mean()+2*rtt.std(ddof=1)):.2f}] ms")
p(f"  samples > 50 ms   : {(rtt > 50).sum()} ({(rtt > 50).mean()*100:.2f}%)")
p(f"  samples > 100 ms  : {(rtt > 100).sum()} ({(rtt > 100).mean()*100:.2f}%)")
p(f"  samples > 200 ms  : {(rtt > 200).sum()} ({(rtt > 200).mean()*100:.2f}%)")

# latency threshold = mean + 3 sigma (a common watchdog criterion)
thr = rtt.mean() + 3 * rtt.std(ddof=1)
p(f"  outlier threshold (mean+3sigma) = {thr:.2f} ms -> "
  f"{(rtt > thr).sum()} sample(s) exceed it")

# jitter between consecutive *successful* samples
okv = ok["rtt_ms"].to_numpy(float)
rtt_seq = okv[~np.isnan(okv)]
d = np.abs(np.diff(rtt_seq))
p("")
stat_block("JITTER  |RTT_i - RTT_i-1| (successive successes)", d)
p(f"  RFC3550-style mean deviation of RTT = "
  f"{np.mean(np.abs(rtt - rtt.mean())):.3f} ms")

# ---- 4. 1-second window columns --------------------------------------------
p("")
p("-" * 78)
p("4. LOGGER'S 1-SECOND WINDOW COLUMNS")
p("-" * 78)
p(f"  window_tx range   : {df['window_tx'].min():.0f} .. {df['window_tx'].max():.0f}"
  f"   (samples per completed-ish 1 s block)")
vc = df["window_tx"].value_counts().sort_index()
p(f"  window_tx counts  : {dict(zip(vc.index.astype(int), vc.values))}")
p(f"  window_loss_pct   : max = {df['window_loss_pct'].max():.2f}%, "
  f"non-zero rows = {(df['window_loss_pct'] > 0).sum()}")
p(f"  window_avg_ms     : {df['window_avg_ms'].min():.2f} .. "
  f"{df['window_avg_ms'].max():.2f} ms, mean {df['window_avg_ms'].mean():.2f}")

# ---- 5. temporal stability --------------------------------------------------
p("")
p("-" * 78)
p("5. TEMPORAL STABILITY (per 5 s bucket)")
p("-" * 78)
df["bucket"] = (df["pc_monotonic_s"] // 5).astype(int)
p(f"  {'t (s)':>12} {'tx':>4} {'rx':>4} {'loss%':>7} {'avg':>7} {'p95':>7} {'max':>7}")
for b, g in df.groupby("bucket"):
    gr = g["rtt_ms"].dropna().to_numpy(float)
    p(f"  {b*5:5d}-{b*5+5:<5d} {len(g):4d} {int(g['ok'].sum()):4d} "
      f"{(1-g['ok'].mean())*100:7.2f} "
      f"{(gr.mean() if gr.size else float('nan')):7.2f} "
      f"{(np.percentile(gr,95) if gr.size else float('nan')):7.2f} "
      f"{(gr.max() if gr.size else float('nan')):7.2f}")

# first half vs second half drift
half = n // 2
a, b = df.iloc[:half], df.iloc[half:]
ar = a["rtt_ms"].dropna().to_numpy(float)
br = b["rtt_ms"].dropna().to_numpy(float)
p("")
p(f"  first  half (0-{span_s/2:.0f}s): loss={(1-a['ok'].mean())*100:.2f}%  "
  f"mean RTT={ar.mean():.2f} ms  p95={np.percentile(ar,95):.2f} ms  n={ar.size}")
p(f"  second half ({span_s/2:.0f}-{span_s:.0f}s): loss={(1-b['ok'].mean())*100:.2f}%  "
  f"mean RTT={br.mean():.2f} ms  p95={np.percentile(br,95):.2f} ms  n={br.size}")
# Welch t-test without scipy
ma, mb = ar.mean(), br.mean()
va, vb = ar.var(ddof=1)/ar.size, br.var(ddof=1)/br.size
t = (mb - ma) / np.sqrt(va + vb)
p(f"  Welch t = {t:+.2f}  (|t|>1.96 => halves differ at ~5%)")

# linear trend of RTT vs time
x = df.loc[ok.index, "pc_monotonic_s"].to_numpy(float)[~np.isnan(okv)]
y = rtt_seq
slope, icept = np.polyfit(x, y, 1)
r = np.corrcoef(x, y)[0, 1]
p(f"  RTT drift        : {slope*1000:+.3f} ms per 1000 s  (r = {r:+.3f}, "
  f"{'no significant drift' if abs(r) < 0.2 else 'TREND PRESENT'})")

# ---- 6. distribution shape / quantisation -----------------------------------
p("")
p("-" * 78)
p("6. DISTRIBUTION SHAPE")
p("-" * 78)
vals, cnts = np.unique(rtt, return_counts=True)
order = np.argsort(-cnts)
p("  most frequent RTT values (1 ms quantisation of ICMP):")
for i in order[:12]:
    p(f"    {vals[i]:6.1f} ms x {cnts[i]:4d}  ({cnts[i]/rtt.size*100:5.2f}%)  "
      f"{'#'*int(cnts[i]/cnts.max()*40)}")
p(f"  distinct values  : {vals.size}  (integer-valued: "
  f"{bool(np.allclose(rtt, np.round(rtt)))})")
p(f"  mode={vals[order[0]]:.0f} ms  median={np.median(rtt):.0f} ms  "
  f"mean={rtt.mean():.2f} ms  -> mean>=median => right-skewed tail")

# latency buckets
p("")
p("  latency histogram:")
edges = [0, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 200, 1e9]
labels = ["<5", "5-10", "10-15", "15-20", "20-25", "25-30", "30-40", "40-50",
          "50-75", "75-100", "100-200", ">=200"]
hist, _ = np.histogram(rtt, bins=edges)
for lab, h in zip(labels, hist):
    p(f"    {lab:>8} ms : {h:4d} ({h/rtt.size*100:5.2f}%)  {'#'*int(h/hist.max()*40)}")

# ---- 7. verdict -------------------------------------------------------------
p("")
p("-" * 78)
p("7. VERDICT / KEY FINDINGS")
p("-" * 78)
p(f"  1. Link stability : {loss/sent*100:.2f}% loss over {span_s:.1f} s "
  f"({sent} probes) -> {'EXCELLENT' if loss/sent < 0.01 else 'ACCEPTABLE' if loss/sent < 0.05 else 'POOR'}")
p(f"  2. Latency        : median {np.median(rtt):.0f} ms, mean {rtt.mean():.2f} ms, "
  f"p95 {np.percentile(rtt,95):.0f} ms, max {rtt.max():.0f} ms")
p(f"  3. Jitter         : mean |delta| = {d.mean():.2f} ms, p95 = "
  f"{np.percentile(d,95):.0f} ms -> "
  f"{'LOW' if d.mean() < 5 else 'MODERATE' if d.mean() < 15 else 'HIGH'}")
p(f"  4. Consistency    : loss free for up to {best} consecutive probes "
  f"({best*span_s/(n-1):.1f} s), worst outage {runs.max()*span_s/(n-1):.0f} ms")
p(f"  5. Drift          : {'stable' if abs(r) < 0.2 else 'significant'} over the run "
  f"(Welch t={t:+.2f})")
p(f"  6. Timing budget  : observed worst-case RTT {rtt.max():.0f} ms is far below the "
  f"1000 ms ping timeout; a 100 ms control period would be "
  f"{'SAFE' if np.percentile(rtt,99) < 100 else 'AT RISK'}")
p(f"  7. Caveat         : rtt_ms has 1 ms resolution and includes Windows ping "
  f"process spawn cost, so it is an upper bound on true link latency.")

# ---- 8. artefacts -----------------------------------------------------------
report = OUTPUT / "分析报告.txt"
report.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"\n[written] {report.resolve()}")

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(2, 2, figsize=(13, 8))
    fig.suptitle(
        f"ESP32_INT_DET node1.csv  |  {n} probes, {span_s:.1f} s, "
        f"loss {loss/sent*100:.2f}%, mean RTT {rtt.mean():.2f} ms")
    ts = df["pc_monotonic_s"]

    a0 = ax[0][0]
    a0.plot(ts, df["rtt_ms"], lw=0.6, color="#1f77b4")
    a0.axhline(rtt.mean(), color="green", ls="--", lw=1,
               label=f"mean {rtt.mean():.2f}")
    a0.axhline(thr, color="red", ls=":", lw=1, label=f"mean+3sd {thr:.0f}")
    bad = df[df["ok"] == 0]
    a0.scatter(bad["pc_monotonic_s"], np.full(len(bad), rtt.max()*0.95),
               marker="x", color="red", s=25, label=f"loss ({len(bad)})")
    a0.set_title("RTT vs time"); a0.set_xlabel("t (s)"); a0.set_ylabel("RTT (ms)")
    a0.legend(fontsize=8); a0.grid(alpha=.3)

    a1 = ax[0][1]
    a1.hist(rtt, bins=range(0, int(rtt.max()) + 2), color="#1f77b4",
            edgecolor="white", lw=.4)
    a1.axvline(np.median(rtt), color="orange", ls="--",
               label=f"median {np.median(rtt):.0f}")
    a1.axvline(rtt.mean(), color="green", ls="--", label=f"mean {rtt.mean():.1f}")
    a1.axvline(np.percentile(rtt, 95), color="red", ls=":",
               label=f"p95 {np.percentile(rtt,95):.0f}")
    a1.set_title("RTT histogram"); a1.set_xlabel("RTT (ms)"); a1.set_ylabel("count")
    a1.legend(fontsize=8); a1.grid(alpha=.3)

    a2 = ax[1][0]
    a2.plot(ts, df["window_loss_pct"] * 100, lw=1, color="crimson")
    a2.set_title("1 s window loss"); a2.set_xlabel("t (s)"); a2.set_ylabel("loss (%)")
    a2.grid(alpha=.3)

    a3 = ax[1][1]
    a3.hist(d, bins=range(0, int(d.max()) + 2), color="#ff7f0e",
            edgecolor="white", lw=.4)
    a3.set_title(f"Jitter |dRTT| (mean {d.mean():.2f} ms)")
    a3.set_xlabel("|RTT_i - RTT_i-1| (ms)"); a3.set_ylabel("count")
    a3.grid(alpha=.3)

    fig.tight_layout()
    figpath = OUTPUT / "统计图.png"
    fig.savefig(figpath, dpi=130)
    print(f"[written] {figpath.resolve()}")
except Exception as exc:  # plotting is optional
    print(f"[figure skipped] {exc}", file=sys.stderr)

sys.exit(0)
