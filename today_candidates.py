"""15시 종가베팅 후보 리포트.

'종가베팅 강화' 조건으로 스캔하고, 결과를 휴대폰에서도 보기 좋은 HTML로 저장합니다.
  reports/YYYY-MM-DD_HHMM.html  : 그날 기록
  reports/latest.html           : 최신본 (Claude 페이지로 올리는 파일)
  reports/latest.txt            : 알림용 한 줄 요약
매도 계획: 다음 날 +2% 지정가 매도, 안 팔리면 종가에 매도.

옵션: --no-open (브라우저로 열지 않음), --force (휴장일에도 실행),
      --at 15:00 (그 시각이 될 때까지 기다렸다가 스캔)
"""
import html
import math
import os
import sys
import time
import webbrowser
from dataclasses import replace
from datetime import datetime

import requests

from dante_scan import PRESETS, UA, exit_label, scan

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "reports")
PRESET = "종가베팅 강화 (추천)"
WEEK = "월화수목금토일"


def tick(price: float) -> int:
    """KRX 호가 단위 (2023년 이후, 코스피·코스닥 공통)."""
    for limit, t in [(2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)]:
        if price < limit:
            return t
    return 1000


def target_price(price: float, pct: float) -> int:
    raw = price * (1 + pct / 100)
    t = tick(raw)
    return int(math.ceil(raw / t) * t)  # 목표 이상이 되도록 올림


def market_open_today() -> bool:
    """오늘 장이 열렸는지 (주말·휴장일이면 False)."""
    try:
        r = requests.get("https://m.stock.naver.com/api/stocks/marketValue/KOSPI?page=1&pageSize=1",
                         headers=UA, timeout=10)
        traded = r.json()["stocks"][0].get("localTradedAt", "")[:10]
        return traded == datetime.now().strftime("%Y-%m-%d")
    except Exception:
        return True  # 확인 실패 시 일단 실행


def index_now():
    out = {}
    for m, label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        try:
            r = requests.get(f"https://m.stock.naver.com/api/index/{m}/basic", headers=UA, timeout=10).json()
            out[label] = (r.get("closePrice", "?"), float(r.get("fluctuationsRatio", "nan")))
        except Exception:
            out[label] = ("?", float("nan"))
    return out


def e(x) -> str:
    return html.escape(str(x))


def pn(v: float) -> str:
    """성적 숫자 색: 플러스 빨강, 마이너스 파랑."""
    return "pos" if v > 0 else "neg" if v < 0 else ""


def sign_cls(v: float) -> str:
    return "up" if v > 0 else "dn" if v < 0 else ""


CSS = """
:root{color-scheme:light dark;--bg:#000;--on:#fff;--onmute:#b8b8b8;--onup:#ff6b7d;--ondn:#7fa6ff;
--card:light-dark(#fff,#1c1c1e);--ink:light-dark(#141414,#f2f2f2);--mute:light-dark(#5c5c5c,#a8a8a8);
--teal:light-dark(#0d7680,#4fc3cc);--claret:light-dark(#990f3d,#ff7a9e)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--on);font:16px/1.55 'Libre Franklin','Noto Sans KR','Malgun Gothic',sans-serif;overflow-x:clip}
.band>.meta{color:var(--onmute)} .idx .up{color:var(--onup)} .idx .dn{color:var(--ondn)}
.card,.empty,.figs div{color:var(--ink)}
.band{padding:clamp(24px,4vw,48px) max(5vw,16px);max-width:1000px;margin:0 auto}
h1{font-size:clamp(32px,7vw,48px);line-height:1.05;margin:0 0 8px;font-weight:800;color:#c9b8ff}
h2{font-size:20px;margin:0 0 12px;font-weight:800}
.meta{color:var(--mute);font-size:14px}
.idx{display:flex;flex-wrap:wrap;gap:8px 20px;margin-top:12px;font-size:15px;font-variant-numeric:tabular-nums}
.up{color:var(--claret)}.dn{color:var(--teal)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,290px),1fr));gap:12px}
.card{background:var(--card);border-radius:14px;padding:16px 18px}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.name{font-size:20px;font-weight:800;color:var(--red)}
:root{--red:light-dark(#d0021b,#ff6b7d);--blue:light-dark(#0a3fd6,#7fa6ff)}
.figs b.pos{color:var(--red)}.figs b.neg{color:var(--blue)}
.code{color:var(--mute);font-size:13px}
.price{font-size:28px;font-weight:800;font-variant-numeric:tabular-nums;margin-top:6px}
.tp{margin-top:10px;padding:10px 12px;border-radius:10px;background:light-dark(#e2f2f3,#12302f)}
.tp b{font-size:22px;color:var(--teal);font-variant-numeric:tabular-nums}
.tp span{display:block;font-size:13px;color:var(--mute)}
dl{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;margin:10px 0 0;font-size:14px}
dt{color:var(--mute)}dd{margin:0;text-align:end;font-variant-numeric:tabular-nums}
.empty{background:var(--card);border-radius:14px;padding:28px 20px;font-size:22px;font-weight:800}
.empty span{display:block;font-size:15px;font-weight:400;color:var(--mute);margin-top:6px}
ol{margin:0;padding-left:22px}ol li{margin:4px 0}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:8px 0 12px}
.figs div{background:var(--card);border-radius:12px;padding:12px 14px}
.figs b{display:block;font-size:26px;font-variant-numeric:tabular-nums}
.figs span{font-size:13px;color:var(--mute)}
.warn{color:var(--onup);font-size:14px}
.ref{padding-top:0}.refnote{color:var(--onmute);font-size:14px;margin:0 0 12px}
.ref .figs b,.refnote b.neg{color:var(--ondn)}.refnote b.pos{color:var(--onup)}
"""


def picks(df):
    return df[df["signal"]] if len(df) else df


def cards_html(cand, p) -> str:
    cards = ""
    for _, r in cand.iterrows():
        tp = target_price(r["price"], p.target_pct)
        past = "없음" if r["bt_n"] == 0 else f"{r['bt_n']}건 · 평균 {r['bt_avg']:+.2f}%"
        cards += f"""<article class=card>
<div class=top><span class=name>{e(r['name'])}</span><span class=code>{e(r['code'])} · {e(r['market'])}</span></div>
<div class=price>{r['price']:,.0f} <small class=up>{r['chg_pct']:+.2f}%</small></div>
<div class=tp><span>다음 날 지정가 (+{p.target_pct:g}%, 지금 가격 기준)</span><b>{tp:,}원</b></div>
<dl><dt>거래대금</dt><dd>{r['value_eok']:,.0f}억</dd><dt>거래량 (20일 평균 대비)</dt><dd>{r['vol_ratio']:.1f}배</dd>
<dt>이 종목 과거 신호</dt><dd>{past}</dd></dl></article>"""
    return f"<div class=cards>{cards}</div>"


def ref_section(ref, p) -> str:
    """지수 하락일 참고 후보: 정식 후보와 따로, 과거 성적을 함께 보여 준다."""
    if ref is None:
        return ""
    rdf, rs = ref
    cand = picks(rdf)
    if not len(cand):
        return ""
    return f"""<section class="band ref"><h2>참고: 지수 하락일 후보 {len(cand)}종목</h2>
<p class=refnote>지수만 빼고 나머지 조건은 모두 맞은 종목입니다. 같은 조건이 <b>지수 하락일</b>에 나왔을 때 지난 2년 성적은
평균 <b class={pn(rs.get('bt_avg', 0))}>{rs.get('bt_avg', float('nan')):+.2f}%</b>,
승률 {rs.get('bt_win', float('nan')):.1f}% (신호 {rs.get('bt_n', 0):,}건)입니다.
지수가 1% 넘게 빠진 날은 특히 나빴습니다 (2026년 12월 분석 기준 평균 약 -1.2%).</p>
{cards_html(cand, p)}</section>"""


def render(df, s, p, now, ref=None) -> str:
    cand = picks(df)
    idx = index_now()
    idx_html = "".join(
        f"<span class={sign_cls(v[1])}>{k} {e(v[0])} <b>{v[1]:+.2f}%</b></span>" for k, v in idx.items())
    n = len(cand)
    n_ref = len(picks(ref[0])) if ref else 0
    if n:
        head = f"오늘 후보 {n}종목"
        body = cards_html(cand, p)
    else:
        down = any(v[1] < 0 for v in idx.values())
        if down and n_ref:
            reason = f"시장 지수가 내리는 날이라 정식 후보는 없습니다. 아래에 참고 후보 {n_ref}종목을 따로 보여 드립니다."
        elif down:
            reason = "시장 지수가 내리는 날이고, 지수를 빼고 봐도 조건에 맞는 종목이 없습니다."
        else:
            reason = "조건을 모두 충족한 종목이 없습니다."
        head = "오늘은 쉬는 날"
        body = f"<div class=empty>오늘은 후보가 없습니다.<span>{reason}</span></div>"
    when = f"{now:%Y년 %m월 %d일} ({WEEK[now.weekday()]}) {now:%H:%M} 기준"
    return f"""<!DOCTYPE html><html lang=ko><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>종가베팅 15시 후보</title>
<meta name="claude:search" content="평일 15시에 자동으로 갱신되는 한국 주식 종가베팅 후보 리포트입니다. 조건에 맞는 종목과 다음 날 걸어 둘 +2% 지정가, 시장 지수, 전략의 과거 성적을 카드로 보여 줍니다. 검정 바탕에 카드를 얹은 스타일입니다.">
<link rel=preconnect href="https://fonts.googleapis.com"><link rel=preconnect href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Libre+Franklin:wght@400;800&family=Noto+Sans+KR:wght@400;800&display=swap" rel=stylesheet>
<style>{CSS}</style></head><body>
<header class=band><h1>{head}</h1><div class=meta>{when} · 전체 {s.get('universe', 0):,}종목 중 거래대금 상위 {s.get('scanned', 0)}종목 분석</div>
<div class=idx>{idx_html}</div></header>
<main class=band style="padding-top:0">{body}</main>
{ref_section(ref, p)}
<section class=band><h2>매매 순서</h2><ol>
<li>15:00~15:20 사이에 매수 (15:20부터는 종가 동시호가라 즉시 체결되지 않습니다)</li>
<li>다음 날 아침 <b>실제 매수가 × {1 + p.target_pct / 100:g}</b> 로 지정가 매도 주문 (카드의 지정가는 위 기준 시각 가격으로 계산)</li>
<li>그날 안 팔리면 종가에 매도</li></ol></section>
<section class=band><h2>이 전략의 지난 2년 성적</h2><div class=meta>{e(exit_label(p))} · 비용 {p.cost_pct}% 차감 · 신호 {s.get('bt_n', 0):,}건</div>
<div class=figs><div><b class={pn(s.get('bt_win', float('nan')) - 50)}>{s.get('bt_win', float('nan')):.1f}%</b><span>승률 (50% 기준)</span></div>
<div><b class={pn(s.get('bt_median', float('nan')))}>{s.get('bt_median', float('nan')):+.2f}%</b><span>중앙값</span></div>
<div><b class={pn(s.get('bt_avg', float('nan')))}>{s.get('bt_avg', float('nan')):+.2f}%</b><span>평균</span></div></div>
<p class=warn>목표가에 못 닿은 날은 종가까지 들고 가서 크게 질 수 있습니다. 위 성적은 종가에 샀다고 가정한 값이라,
15:00~15:20 매수가와는 차이가 날 수 있습니다.
과거 성적은 미래를 보장하지 않으며 투자 권유가 아닙니다.</p></section>
</body></html>"""


def summary_line(df, p, now, ref=None) -> str:
    cand = picks(df)
    if not len(cand):
        n_ref = len(picks(ref[0])) if ref else 0
        extra = f", 지수 하락일 참고 후보 {n_ref}종목" if n_ref else ""
        return f"{now:%m/%d %H:%M} 종가베팅 후보 없음 (쉬는 날){extra}"
    items = ", ".join(f"{r['name']} {r['price']:,.0f}→지정가 {target_price(r['price'], p.target_pct):,}"
                      for _, r in cand.head(4).iterrows())
    more = f" 외 {len(cand) - 4}" if len(cand) > 4 else ""
    return f"{now:%m/%d %H:%M} 종가베팅 후보 {len(cand)}종목: {items}{more}"


def wait_until(hhmm: str):
    """지정 시각(오늘 HH:MM)이 아직 안 됐으면 그때까지 기다린다."""
    h, m = map(int, hhmm.split(":"))
    target = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
    left = (target - datetime.now()).total_seconds()
    if left > 0:
        print(f"{hhmm}까지 {left / 60:.1f}분 기다립니다…", flush=True)
        time.sleep(left)


def main():
    if "--force" not in sys.argv and not market_open_today():
        print("CLOSED: 오늘은 장이 열리지 않았습니다. (--force 로 강제 실행)")
        return
    if "--at" in sys.argv:  # 예: --at 15:00 → 15:00 데이터로 스캔
        wait_until(sys.argv[sys.argv.index("--at") + 1])
    now = datetime.now()
    p = PRESETS[PRESET]
    df, s = scan(p)
    ref = scan(replace(p, need_idx_up=False, need_idx_down=True))  # 지수 하락일 참고 후보
    page = render(df, s, p, now, ref)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{now:%Y-%m-%d_%H%M}.html")
    for f in (path, os.path.join(OUT_DIR, "latest.html")):
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(page)
    line = summary_line(df, p, now, ref)
    with open(os.path.join(OUT_DIR, "latest.txt"), "w", encoding="utf-8") as fh:
        fh.write(line)
    print(line)
    print(f"저장: {path}")
    if "--no-open" not in sys.argv:
        webbrowser.open("file:///" + path.replace("\\", "/"))


if __name__ == "__main__":
    main()
