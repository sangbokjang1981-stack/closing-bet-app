"""종가베팅 스캐너 (핵심 로직).

데이터: 네이버 증권 공개 시세 (장중에는 당일 봉이 실시간으로 포함됨).
이 코드는 차트 조건에 맞는 '후보'를 고를 뿐, 상승을 보장하지 않습니다.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0"}
LIST_URL = "https://m.stock.naver.com/api/stocks/marketValue/{market}?page={page}&pageSize=100"
CHART_URL = "https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count={count}&requestType=0"
LIMIT_UP = 29.0  # 상한가(30%) 근처: 종가에 사기 어려움 → 항상 제외


@dataclass
class Params:
    markets: tuple = ("KOSPI", "KOSDAQ")
    min_value_eok: float = 100.0   # 최소 거래대금 (억원)
    chg_min: float = 2.0           # 당일 등락률 하한 (%)
    chg_max: float = 15.0          # 당일 등락률 상한 (%)
    max_wick: float = 0.3          # 윗꼬리 비율 상한 (고가-종가)/(고가-저가)
    vol_mult: float = 2.0          # 거래량 배수 (20일 평균 대비)
    need_vol: bool = False         # 거래량 급증을 필수로
    need_hi60: bool = False        # 60일 신고가(종가 기준 돌파) 필수
    need_idx_up: bool = False      # 해당 시장 지수가 오늘 상승 중이어야 함
    need_idx_down: bool = False    # 지수 하락일만 (참고 후보용)
    need_gt224: bool = True        # 종가 > 224일선 필수
    max_above_224: float = 15.0    # 224일선 대비 이격 상한 (%) - '초입'
    min_score: int = 4             # 단테 선택 조건 중 최소 충족 개수 (0~6)
    cost_pct: float = 0.25         # 왕복 거래비용 (수수료+세금, %)
    exit_mode: str = "open"        # 매도 방법: EXIT_MODES 참고
    target_pct: float = 2.0        # limit 모드: 다음 날 지정가 목표 (%)
    hold_days: int = 5             # hold 모드: 보유 거래일 수


EXIT_MODES = {
    "open": "다음 날 시가에 매도",
    "limit": "다음 날 목표가 지정가 매도, 안 팔리면 종가에 매도",
    "close": "다음 날 종가에 매도",
    "hold": "N일 보유 후 종가에 매도",
}


def exit_label(p: "Params") -> str:
    if p.exit_mode == "limit":
        return f"다음 날 +{p.target_pct:g}% 지정가 매도, 안 팔리면 종가"
    if p.exit_mode == "hold":
        return f"{p.hold_days}거래일 보유 후 종가 매도"
    return EXIT_MODES[p.exit_mode]


PRESETS = {
    "종가베팅 강화 (추천)": Params(
        min_value_eok=50, chg_min=5, chg_max=20, max_wick=0.2, vol_mult=2.5,
        need_vol=True, need_hi60=True, need_idx_up=True, need_gt224=False, min_score=0,
        exit_mode="limit", target_pct=2.0),
    "단테 밥그릇": Params(),
}
PRESET_NOTES = {
    "종가베팅 강화 (추천)": "5~20% 상승한 장대양봉이 고가 근처에서 끝나고, 거래량이 터지면서 60일 신고가를 돌파하고, "
                     "시장 지수도 오르는 날. 과거 2년 검증에서 상한가를 빼고 가장 나았던 조합입니다.",
    "단테 밥그릇": "224일선 위 초입, 112일선 우상향, 바닥을 다진 밥그릇 모양을 점수로 매깁니다.",
}

CHECKS = {
    "c_near224": "224일선 초입(이격 작음)",
    "c_vol": "거래량 급증(매집봉)",
    "c_short": "단기 정배열(5>20, 종가>20)",
    "c_ma112up": "112일선 우상향",
    "c_above112": "종가 > 112일선",
    "c_bowl": "밥그릇 바닥(최근 60일 신저가 없음)",
}


# ---------------------------------------------------------------- 데이터
def _num(s) -> float:
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return np.nan


def fetch_universe(p: Params) -> pd.DataFrame:
    rows = []
    for market in p.markets:
        page = 1
        while True:
            r = requests.get(LIST_URL.format(market=market, page=page), headers=UA, timeout=10)
            r.raise_for_status()
            stocks = r.json().get("stocks", [])
            if not stocks:
                break
            for s in stocks:
                rows.append({
                    "code": s["itemCode"],
                    "name": s["stockName"],
                    "market": market,
                    "type": s.get("stockEndType"),
                    "price": _num(s["closePrice"]),
                    "chg_pct": _num(s["fluctuationsRatio"]),
                    "value_eok": _num(s["accumulatedTradingValue"]) / 100,  # 백만원 → 억원
                    "tradable": s.get("tradeStopType", {}).get("name") == "TRADING",
                    "traded_at": s.get("localTradedAt"),
                })
            page += 1
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # 일반 주식만 (ETF/ETN/스팩/우선주 제외), 거래정지 제외
    df = df[(df["type"] == "stock") & df["tradable"]]
    df = df[~df["name"].str.contains("스팩|SPAC", regex=True)]
    df = df[~df["name"].str.match(r".*(우|우B|우C|\d우)$")]
    return df.reset_index(drop=True)


def fetch_chart(code: str, count: int = 750) -> pd.DataFrame:
    r = requests.get(CHART_URL.format(code=code, count=count), headers=UA, timeout=10)
    r.raise_for_status()
    text = r.content.decode("euc-kr", errors="ignore")
    items = re.findall(r'data="([^"]+)"', text)
    recs = [it.split("|") for it in items]
    df = pd.DataFrame(recs, columns=["date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[df["volume"] > 0]  # 거래 없는 날 제거
    return df.set_index("date")


# ---------------------------------------------------------------- 조건
def add_signals(d: pd.DataFrame, p: Params, idx: pd.DataFrame | None = None) -> pd.DataFrame:
    d = d.copy()
    c, o, h, l, v = d["close"], d["open"], d["high"], d["low"], d["volume"]
    for n in (5, 20, 112, 224):
        d[f"ma{n}"] = c.rolling(n).mean()
    d["chg_pct"] = (c / c.shift(1) - 1) * 100
    d["vol_ratio"] = v / v.shift(1).rolling(20).mean()
    rng = (h - l).replace(0, np.nan)
    d["wick"] = ((h - c) / rng).fillna(0)
    d["above224"] = (c / d["ma224"] - 1) * 100
    d["value_eok"] = c * v / 1e8
    d["hi60"] = c >= h.shift(1).rolling(60).max()
    if idx is not None:
        ic = idx["close"].reindex(d.index)
        d["idx_chg"] = (ic / ic.shift(1) - 1) * 100
    else:
        d["idx_chg"] = np.nan
    low250 = l.rolling(250, min_periods=200).min()
    low60 = l.rolling(60).min()

    # 필수 조건
    req = (
        (c > o) & (d["wick"] <= p.max_wick)                # 양봉 + 고가 근처 마감
        & d["chg_pct"].between(p.chg_min, p.chg_max)       # 적정 상승률
        & (d["chg_pct"] < LIMIT_UP)                        # 상한가 제외
        & (d["value_eok"] >= p.min_value_eok)              # 유동성
    )
    if p.need_gt224:
        req &= c > d["ma224"]
    if p.need_vol:
        req &= d["vol_ratio"] >= p.vol_mult
    if p.need_hi60:
        req &= d["hi60"]
    if p.need_idx_up:
        req &= d["idx_chg"] > 0
    if p.need_idx_down:
        req &= d["idx_chg"] < 0
    d["req"] = req

    # 단테 선택 조건 (점수)
    d["c_near224"] = (c > d["ma224"]) & (d["above224"] <= p.max_above_224)
    d["c_vol"] = d["vol_ratio"] >= p.vol_mult
    d["c_short"] = (d["ma5"] > d["ma20"]) & (c > d["ma20"])
    d["c_ma112up"] = d["ma112"] > d["ma112"].shift(20)
    d["c_above112"] = c > d["ma112"]
    d["c_bowl"] = (low60 > low250) & (c <= low250 * 2.5)
    d["score"] = d[list(CHECKS)].sum(axis=1)
    d["signal"] = d["req"] & (d["score"] >= p.min_score)

    # 종가 매수 → 선택한 방법으로 매도했을 때 수익률 (비용 차감 전)
    d["ret_next_open"] = exit_returns(d, p)
    return d


def exit_returns(d: pd.DataFrame, p: Params) -> pd.Series:
    c = d["close"]
    o1, h1, c1 = d["open"].shift(-1), d["high"].shift(-1), c.shift(-1)
    if p.exit_mode == "limit":
        tgt = c * (1 + p.target_pct / 100)
        # 시가가 이미 목표 이상이면 시가에 체결, 장중 고가가 닿으면 목표가, 아니면 종가
        sell = np.where(o1 >= tgt, o1, np.where(h1 >= tgt, tgt, c1))
        sell = pd.Series(sell, index=d.index).where(c1.notna())
    elif p.exit_mode == "close":
        sell = c1
    elif p.exit_mode == "hold":
        sell = c.shift(-p.hold_days)
    else:
        sell = o1
    return (sell / c - 1) * 100


# ---------------------------------------------------------------- 스캔
def _analyze(row: dict, p: Params, idx: dict) -> dict | None:
    try:
        d = add_signals(fetch_chart(row["code"]), p, idx.get(row["market"]))
    except Exception:
        return None
    if len(d) < 260:
        return None
    today = d.iloc[-1]
    hist = d.iloc[:-1]  # 오늘 제외 (미래 수익률 모름)
    past = hist[hist["signal"]]["ret_next_open"].dropna()
    base = hist["ret_next_open"].dropna()
    return {
        **row,
        "bar_date": d.index[-1].date(),
        "signal": bool(today["signal"]),
        "req": bool(today["req"]),
        "score": int(today["score"]),
        "vol_ratio": round(float(today["vol_ratio"]), 2),
        "above224": round(float(today["above224"]), 1),
        "wick": round(float(today["wick"]), 2),
        "hi60": bool(today["hi60"]),
        "idx_chg": round(float(today["idx_chg"]), 2),
        **{k: bool(today[k]) for k in CHECKS},
        "bt_n": int(len(past)),
        "bt_win": round(float((past > p.cost_pct).mean() * 100), 1) if len(past) else np.nan,
        "bt_avg": round(float(past.mean() - p.cost_pct), 2) if len(past) else np.nan,
        "_past": past.tolist(),
        "_base": base.tolist(),
    }


def summarize(past: np.ndarray, base: np.ndarray, cost: float) -> dict:
    net, bnet = past - cost, base - cost
    out = {"bt_n": int(len(net)), "base_win": float((bnet > 0).mean() * 100), "base_avg": float(bnet.mean())}
    if len(net):
        trimmed = net[net < np.quantile(net, 0.95)] if len(net) >= 20 else net
        out.update(bt_win=float((net > 0).mean() * 100), bt_avg=float(net.mean()),
                   bt_median=float(np.median(net)), bt_trim=float(trimmed.mean()),
                   bt_big=float((net >= 2).mean() * 100))
    else:
        out.update(bt_win=np.nan, bt_avg=np.nan, bt_median=np.nan, bt_trim=np.nan, bt_big=np.nan)
    return out


def scan(p: Params, progress=None, workers: int = 8):
    uni = fetch_universe(p)
    if uni.empty:
        return pd.DataFrame(), {}
    idx = {}
    for m in p.markets:
        try:
            idx[m] = fetch_chart(m)
        except Exception:
            pass
    pre = uni[(uni["value_eok"] >= p.min_value_eok)].to_dict("records")
    out = []
    with ThreadPoolExecutor(workers) as ex:
        for i, res in enumerate(ex.map(lambda r: _analyze(r, p, idx), pre)):
            if res:
                out.append(res)
            if progress:
                progress((i + 1) / max(len(pre), 1))
    df = pd.DataFrame(out)
    if df.empty:
        return df, {}

    all_past = np.concatenate([np.array(x, dtype=float) for x in df["_past"]])
    all_base = np.concatenate([np.array(x, dtype=float) for x in df["_base"]])
    summary = {
        "universe": len(uni),
        "scanned": len(df),
        "signals_today": int(df["signal"].sum()),
        **summarize(all_past, all_base, p.cost_pct),
        "past_returns": all_past,
    }
    df = df.drop(columns=["_past", "_base"])
    df = df.sort_values(["signal", "req", "score", "vol_ratio"], ascending=False).reset_index(drop=True)
    return df, summary


if __name__ == "__main__":
    import time
    for name, p in PRESETS.items():
        t = time.time()
        res, s = scan(p)
        print(f"\n[{name}] {time.time() - t:.1f}s", {k: (round(v, 2) if isinstance(v, float) else v)
                                                   for k, v in s.items() if k != "past_returns"})
        cols = ["name", "market", "price", "chg_pct", "value_eok", "score", "vol_ratio", "bt_n", "bt_avg"]
        print(res[res["signal"]][cols].to_string())
