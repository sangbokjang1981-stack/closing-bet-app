"""종가베팅 휴대폰 앱: 열 때마다 지금 시세로 스캔하고, 켜 두면 장중 3분마다 다시 스캔합니다.

조건과 화면은 dante_scan.py, today_candidates.py 를 그대로 씁니다.
시세를 제대로 못 받으면 '후보 없음'이 아니라 오류로 표시합니다.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import dante_scan as ds
from today_candidates import PRESET, render

KST = ZoneInfo("Asia/Seoul")
MIN_CHART_OK = 0.9  # 차트를 이 비율 이상 받아야 결과를 믿는다

st.set_page_config(page_title="종가베팅 후보", page_icon="📈", layout="wide")


def market_hours(now: datetime) -> bool:
    return now.weekday() < 5 and 900 <= now.hour * 100 + now.minute <= 1540


@st.cache_data(show_spinner="시세를 받아 스캔하는 중입니다…", max_entries=2)
def run_scan(slot: str):
    """slot 이 바뀔 때만 다시 스캔한다. 실패하면 예외를 내므로 실패 결과는 저장되지 않는다."""
    p = ds.PRESETS[PRESET]
    uni = ds.fetch_universe(p)
    if uni.empty or set(uni["market"]) != set(p.markets):
        raise RuntimeError("종목 목록을 받지 못했습니다.")
    idx = {m: ds.fetch_chart(m) for m in p.markets}
    if any(len(d) < 2 for d in idx.values()):
        raise RuntimeError("지수 차트를 받지 못했습니다.")
    traded = pd.to_datetime(uni["traded_at"], errors="coerce", utc=True).max()
    if pd.isna(traded):
        raise RuntimeError("시세 시각을 확인하지 못했습니다.")
    traded = traded.tz_convert(KST).to_pydatetime()
    if any(d.index[-1].date() != traded.date() for d in idx.values()):
        raise RuntimeError("지수 차트가 아직 오늘 것으로 바뀌지 않았습니다.")

    rows = uni[uni["value_eok"] >= p.min_value_eok].to_dict("records")

    def load(row):
        for _ in range(2):  # 한 번 실패하면 다시 시도
            try:
                return row["code"], ds.fetch_chart(row["code"])
            except Exception:
                pass
        return row["code"], None

    with ThreadPoolExecutor(8) as ex:
        charts = {c: d for c, d in ex.map(load, rows) if d is not None}
    if rows and len(charts) < len(rows) * MIN_CHART_OK:
        raise RuntimeError(f"차트를 {len(rows)}개 중 {len(charts)}개만 받았습니다.")

    def analyze(params):  # ds.scan 과 같은 계산을, 이미 받은 차트로 한다
        out = []
        for r in rows:
            if r["code"] not in charts:
                continue
            res = analyze_row(r, params, idx, charts[r["code"]])
            if res:
                out.append(res)
        if not out:
            return pd.DataFrame(), {}
        df = pd.DataFrame(out)
        past = pd.Series([v for x in df["_past"] for v in x], dtype=float).to_numpy()
        base = pd.Series([v for x in df["_base"] for v in x], dtype=float).to_numpy()
        s = {"universe": len(uni), "scanned": len(df), "signals_today": int(df["signal"].sum()),
             **ds.summarize(past, base, params.cost_pct)}
        df = df.drop(columns=["_past", "_base"]).sort_values(
            ["signal", "req", "score", "vol_ratio"], ascending=False).reset_index(drop=True)
        return df, s

    df, s = analyze(p)
    if df.empty:
        raise RuntimeError("분석할 종목이 없습니다. 장 시작 직후라면 잠시 뒤에 다시 여세요.")
    ref = analyze(replace(p, need_idx_up=False, need_idx_down=True))
    return render(df, s, p, traded, ref), traded


def analyze_row(row, params, idx, chart):
    """ds._analyze 를 그대로 쓰되, 차트는 다시 받지 않는다."""
    return _analyze_with(chart)(row, params, idx)


def _analyze_with(chart):
    import types
    g = dict(ds._analyze.__globals__, fetch_chart=lambda code: chart)
    return types.FunctionType(ds._analyze.__code__, g)


st.html("""<style>
[data-testid=stHeader],[data-testid=stToolbar]{display:none}
.stApp{background:#000}
[data-testid=stMainBlockContainer]{padding:12px 0 0;max-width:1000px}
[data-testid=stButton]{padding:0 max(5vw,16px)}
[data-testid=stAlert]{margin:0 max(5vw,16px);width:auto}
.stApp [data-testid=stAlert] p{color:#ffe9a8}
[data-testid=stAlert],[data-testid=stAlert] *{background-color:#2b2410!important}
.stApp .band,.stApp .band h2,.stApp .band ol,.stApp .band li,.stApp .band li b{color:#fff}
.stApp dl{padding:0}.stApp dl dt,.stApp dl dd{margin:0;padding:0}
</style>""")


@st.fragment(run_every="60s")
def page():
    now = datetime.now(KST)
    step = 3 if market_hours(now) else 30
    slot = f"{now:%Y%m%d%H}{now.minute // step}/{step}"
    if st.button("지금 다시 스캔", use_container_width=True):
        run_scan.clear()
    try:
        html, traded = run_scan(slot)
    except Exception as ex:
        st.error(f"시세를 제대로 받지 못해 결과를 보여 드리지 않습니다. '후보 없음'이라는 뜻이 아닙니다.\n\n원인: {ex}")
        return
    if traded.date() != now.date():
        st.warning(f"오늘 시세가 아닙니다. {traded:%m월 %d일} 장 결과입니다. (휴장일이거나 장 시작 전)")
    elif market_hours(now) and now.hour < 15:
        st.info("아직 15시 전이라 거래량이 덜 쌓였습니다. 후보는 바뀔 수 있으니 15:00~15:20에 다시 확인하세요.")
    elif now.hour * 100 + now.minute >= 1520:
        st.info("오늘 매수 시간(15:00~15:20)이 지났습니다. 참고용으로 보세요.")
    css = "".join(re.findall(r"<style>.*?</style>", html, re.S))
    body = re.search(r"<body>(.*)</body>", html, re.S).group(1)
    if traded.date() != now.date():  # 지난 장 결과를 오늘 것으로 오해하지 않게
        day = f"{traded.month}월 {traded.day}일"
        body = body.replace("<h1>오늘 후보", f"<h1>{day} 후보").replace("<h1>오늘은 쉬는 날", f"<h1>{day}은 쉬는 날")
        body = body.replace("오늘은 후보가 없습니다.", f"{day}에는 후보가 없었습니다.")
    st.html(css + body)


page()
