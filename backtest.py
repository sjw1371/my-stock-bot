# -*- coding: utf-8 -*-
"""
backtest.py
- [엔진 1] 6대 자산 팩터 기반 포트폴리오 과거 10년 종합 백테스팅 (CAGR, MDD, 샤프 지수, 벤치마크 비교)
- [엔진 2] 미래 10년 정기 적립 & 배당 재투자 복리 자산 성장 & 월 배당금 달성 시뮬레이터
- [엔진 3] 개별 종목 SEPA & VCP 기술적 백테스팅
"""

import sys
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timedelta

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from data_fetch import clean_ticker, NAME_DICT


# 6대 자산군 대표 프록시 티커 및 연평균 기대 배당률
FACTOR_PROXIES = {
    "🌱 글로벌 코어 지수": {"ticker": "SPY", "name": "S&P 500 (SPY)", "div_yield": 0.013},
    "💰 고배당 & 인컴": {"ticker": "SCHD", "name": "미국배당다우존스 (SCHD)", "div_yield": 0.038},
    "🤖 테마 & 미래혁신": {"ticker": "QQQ", "name": "나스닥 테크 (QQQ)", "div_yield": 0.006},
    "🚀 퀀트 스윙 & 모멘텀": {"ticker": "MTUM", "name": "모멘텀 지수 (MTUM)", "div_yield": 0.010},
    "🪙 대체자산 (코인)": {"ticker": "BTC-USD", "name": "비트코인 (BTC)", "div_yield": 0.0},
    "💵 안전 현금": {"ticker": "CASH", "name": "안전 현금 (단기금리)", "div_yield": 0.030}
}

BACKTEST_LIMITATIONS_NOTICE = (
    "백테스트 한계 고지: (1) 일봉 종가 기준 신호·익일/당일 시가 갭다운 체결 가정(장중 호가 슬리피지·유동성 제약 제외), "
    "(2) 정적 프록시/유니버스 기반 생존자 편향 가능성, (3) 해외자산 환전 스프레드(약 0.1~0.4%) 및 "
    "일반계좌 배당소득세(15.4%)·양도세(22%)는 보수적 시나리오 미적용 시 세전 기준입니다."
)

_HIGH_CORR_THEME_KEYWORDS = (
    "반도체", "AI", "전력", "휴머노이드", "로봇", "테크", "나스닥", "NASDAQ",
    "NVDA", "AVGO", "MU", "SNDK", "SMCI", "ARM", "TSM", "QQQ", "SOXX", "SMH",
    "487230", "0053L0", "0035T0", "368590", "381170"
)


def check_theme_concentration(category_weights: dict = None, holdings_df: pd.DataFrame = None) -> dict:
    """
    고상관 기술·테마(반도체/AI/전력/빅테크/스윙) 자산 쏠림 위험을 진단하고 경고 반환
    """
    cat_w = category_weights or {}
    theme_w = float(cat_w.get("🤖 테마 & 미래혁신", 0.0))
    swing_w = float(cat_w.get("🚀 퀀트 스윙 & 모멘텀", 0.0))
    # 글로벌 코어 지수 내 미국 테크 상관 노출(약 35% 가정) 가중 합산
    core_tech_proxy = float(cat_w.get("🌱 글로벌 코어 지수", 0.0)) * 0.35
    correlated_pct = round((theme_w + swing_w + core_tech_proxy) * 100.0, 1)

    holding_theme_pct = 0.0
    matched_names = []
    if holdings_df is not None and not holdings_df.empty and '평가금액(원)' in holdings_df.columns:
        tot_eval = float(holdings_df['평가금액(원)'].sum())
        if tot_eval > 0:
            for _, r in holdings_df.iterrows():
                nm = str(r.get('종목명', '')).upper()
                tk = str(r.get('티커', '')).upper()
                if any(k.upper() in nm or k.upper() in tk for k in _HIGH_CORR_THEME_KEYWORDS):
                    holding_theme_pct += float(r.get('평가금액(원)', 0.0)) / tot_eval * 100.0
                    matched_names.append(str(r.get('종목명', tk)))

    effective_pct = max(correlated_pct, round(holding_theme_pct, 1))
    is_concentrated = effective_pct >= 45.0
    if effective_pct >= 60.0:
        level = "🔴 고위험 쏠림"
        msg = f"고상관 테크·테마 실질 노출 약 {effective_pct:.1f}%로 금리·나스닥 급락 시 동반 낙폭 위험이 큽니다."
    elif is_concentrated:
        level = "🟡 편중 주의"
        msg = f"고상관 테크·테마 실질 노출 약 {effective_pct:.1f}%입니다. 배당/국채/현금 버퍼로 상관관계를 낮추세요."
    else:
        level = "🟢 분산 양호"
        msg = f"고상관 테마·성장 노출({effective_pct:.1f}%)이 적정 범위 내에서 분산되어 있습니다."

    return {
        'is_concentrated': is_concentrated,
        'correlated_pct': effective_pct,
        'theme_swing_pct': round((theme_w + swing_w) * 100.0, 1),
        'matched_holdings': matched_names,
        'level': level,
        'message': msg
    }


def _simulate_rebalanced_returns(
    daily_returns: pd.DataFrame,
    category_weights: dict,
    rebalance_freq: str = "매월",
    friction_rate: float = 0.0
) -> pd.Series:
    """
    리밸런싱 주기(없음/매월/분기/연간) 및 거래·환전 마찰 비용을 반영한 일별 포트폴리오 수익률 계산
    """
    target_w = {}
    for cat_name, w in category_weights.items():
        if w <= 0 or cat_name not in FACTOR_PROXIES:
            continue
        tk = FACTOR_PROXIES[cat_name]["ticker"]
        target_w[tk] = target_w.get(tk, 0.0) + float(w)

    tot = sum(target_w.values())
    if tot <= 0:
        return pd.Series(0.0, index=daily_returns.index)
    target_w = {k: v / tot for k, v in target_w.items()}

    cash_daily_ret = (1.0 + 0.030) ** (1.0 / 252.0) - 1.0
    curr_alloc = dict(target_w)
    port_rets = []

    freq_str = str(rebalance_freq or "매월")
    prev_period = None

    for dt, row in daily_returns.iterrows():
        if "없음" in freq_str:
            cur_period = None
        elif "분기" in freq_str:
            cur_period = (dt.year, (dt.month - 1) // 3)
        elif "연간" in freq_str:
            cur_period = dt.year
        else:
            cur_period = (dt.year, dt.month)

        rebal_cost = 0.0
        if prev_period is not None and cur_period is not None and cur_period != prev_period:
            turnover = sum(abs(curr_alloc.get(tk, 0.0) - target_w.get(tk, 0.0)) for tk in target_w) * 0.5
            rebal_cost = turnover * friction_rate
            curr_alloc = dict(target_w)
        prev_period = cur_period

        day_r = 0.0
        new_alloc = {}
        for tk, w_i in curr_alloc.items():
            r_i = cash_daily_ret if tk == "CASH" else float(row[tk]) if tk in row and pd.notna(row[tk]) else 0.0
            day_r += w_i * r_i
            new_alloc[tk] = w_i * (1.0 + r_i)

        day_net = day_r - rebal_cost
        port_rets.append(day_net)
        denom = sum(new_alloc.values())
        if denom > 0:
            curr_alloc = {tk: v / denom for tk, v in new_alloc.items()}

    return pd.Series(port_rets, index=daily_returns.index)


def run_portfolio_historical_backtest(
    initial_capital: float = 39000000.0,
    period: str = "5y",
    category_weights: dict = None,
    rebalance_freq: str = "매월",
    apply_friction_conservative: bool = False
) -> dict:
    """
    내 6대 자산 팩터 포트폴리오의 과거(3년/5년/10년) 실제 데이터 기반 종합 백테스팅 엔진
    (리밸런싱 주기, 배당/세금/환율 마찰 보수적 시나리오, 고상관 테마 쏠림 경고 포함)
    """
    if category_weights is None:
        category_weights = {
            "🌱 글로벌 코어 지수": 0.35,
            "💰 고배당 & 인컴": 0.30,
            "🤖 테마 & 미래혁신": 0.15,
            "🚀 퀀트 스윙 & 모멘텀": 0.10,
            "🪙 대체자산 (코인)": 0.02,
            "💵 안전 현금": 0.08
        }

    # 1. 과거 데이터 다운로드 (프록시 자산 + 벤치마크)
    proxy_tickers = [info["ticker"] for cat, info in FACTOR_PROXIES.items() if info["ticker"] != "CASH"]
    bm_tickers = ["SPY", "^KS11"]
    all_download_tickers = list(set(proxy_tickers + bm_tickers))

    try:
        raw_df = yf.download(all_download_tickers, period=period, progress=False)
        if raw_df.empty:
            return None
    except Exception:
        return None

    # MultiIndex 정규화
    close_df = pd.DataFrame()
    if isinstance(raw_df.columns, pd.MultiIndex):
        if 'Close' in raw_df.columns.levels[0]:
            close_df = raw_df['Close'].copy()
        elif 'Close' in raw_df.columns.levels[1]:
            close_df = raw_df.xs('Close', axis=1, level=1).copy()
        else:
            close_df = raw_df.copy()
    else:
        close_df = raw_df.copy()

    close_df = close_df.ffill().dropna()
    if len(close_df) < 50:
        return None

    # 2. 일별 수익률 계산
    daily_returns = close_df.pct_change().dropna()
    
    # 3. 포트폴리오 합성 일별 수익률 계산 (리밸런싱 주기 및 거래·환전 마찰 반영)
    friction_rate = 0.0035 if apply_friction_conservative else 0.0
    port_daily_ret = _simulate_rebalanced_returns(
        daily_returns=daily_returns,
        category_weights=category_weights,
        rebalance_freq=rebalance_freq,
        friction_rate=friction_rate
    )
    theme_warning = check_theme_concentration(category_weights=category_weights)

    # 4. 누적 자산 성장 곡선 (Equity Curve)
    port_equity = (1.0 + port_daily_ret).cumprod() * float(initial_capital)
    
    # 벤치마크 S&P 500 및 KOSPI 누적 성장 곡선
    spy_ret = daily_returns['SPY'] if 'SPY' in daily_returns else port_daily_ret
    spy_equity = (1.0 + spy_ret).cumprod() * float(initial_capital)

    ks_ret = daily_returns['^KS11'] if '^KS11' in daily_returns else (spy_ret * 0.4)
    ks_equity = (1.0 + ks_ret).cumprod() * float(initial_capital)

    # 5. 핵심 성과 지표 계산
    total_days = (port_equity.index[-1] - port_equity.index[0]).days
    years = total_days / 365.25 if total_days > 0 else 1.0

    final_port_val = float(port_equity.iloc[-1])
    port_total_return = (final_port_val - initial_capital) / initial_capital * 100.0
    port_cagr = ((final_port_val / initial_capital) ** (1.0 / years) - 1.0) * 100.0 if years > 0 else 0.0

    # MDD (최대 낙폭)
    port_peak = port_equity.cummax()
    port_dd = (port_equity - port_peak) / port_peak
    port_mdd = float(port_dd.min()) * 100.0

    # 연간 변동성 및 샤프 지수
    annual_vol = float(port_daily_ret.std() * np.sqrt(252)) * 100.0
    rf_rate = 3.0  # 무위험 수익률 3.0%
    sharpe_ratio = (port_cagr - rf_rate) / annual_vol if annual_vol > 0 else 1.0

    # 벤치마크 성과
    final_spy_val = float(spy_equity.iloc[-1])
    spy_cagr = ((final_spy_val / initial_capital) ** (1.0 / years) - 1.0) * 100.0
    spy_peak = spy_equity.cummax()
    spy_mdd = float(((spy_equity - spy_peak) / spy_peak).min()) * 100.0

    final_ks_val = float(ks_equity.iloc[-1])
    ks_cagr = ((final_ks_val / initial_capital) ** (1.0 / years) - 1.0) * 100.0
    ks_peak = ks_equity.cummax()
    ks_mdd = float(((ks_equity - ks_peak) / ks_peak).min()) * 100.0

    # 누적 예상 배당금 수익 (보수적 시나리오 시 배당소득세 15.4% 차감 반영)
    tax_haircut = 0.846 if apply_friction_conservative else 1.0
    weighted_div_yield = sum([
        w * FACTOR_PROXIES[cat]["div_yield"] for cat, w in category_weights.items() if cat in FACTOR_PROXIES
    ]) * tax_haircut
    est_total_dividend_paid = float(port_equity.mean() * weighted_div_yield * years)

    # 시계열 차트 데이터프레임
    hist_chart_df = pd.DataFrame({
        'Date': port_equity.index,
        '내 포트폴리오': port_equity.values,
        'S&P 500 (SPY)': spy_equity.values,
        '코스피 (KOSPI)': ks_equity.values,
        '투자 원금': [initial_capital] * len(port_equity)
    }).set_index('Date')

    # 연도별 수익률 비교 테이블
    yearly_df = pd.DataFrame({
        '포트폴리오': port_daily_ret,
        'S&P 500': spy_ret,
        '코스피': ks_ret
    }).resample('YE').apply(lambda x: (1 + x).prod() - 1) * 100.0

    yearly_records = []
    for dt, row in yearly_df.iterrows():
        yearly_records.append({
            "연도": f"{dt.year}년",
            "내 포트폴리오": f"{row['포트폴리오']:+.1f}%",
            "S&P 500": f"{row['S&P 500']:+.1f}%",
            "코스피": f"{row['코스피']:+.1f}%",
            "초과성과(vs코스피)": f"{row['포트폴리오'] - row['코스피']:+.1f}%"
        })

    return {
        'initial_capital': initial_capital,
        'final_capital': final_port_val,
        'total_return_pct': port_total_return,
        'cagr': port_cagr,
        'mdd': port_mdd,
        'sharpe': sharpe_ratio,
        'annual_vol': annual_vol,
        'weighted_div_yield': weighted_div_yield * 100.0,
        'est_total_dividend_paid': est_total_dividend_paid,
        'years': round(years, 1),
        'spy_cagr': spy_cagr,
        'spy_mdd': spy_mdd,
        'ks_cagr': ks_cagr,
        'ks_mdd': ks_mdd,
        'rebalance_freq': rebalance_freq,
        'apply_friction_conservative': apply_friction_conservative,
        'theme_warning': theme_warning,
        'limitations_notice': BACKTEST_LIMITATIONS_NOTICE,
        'hist_chart_df': hist_chart_df,
        'yearly_records': yearly_records
    }


def run_future_wealth_projection(
    initial_capital: float = 39000000.0,
    monthly_contribution: float = 1000000.0,
    annual_growth_rate: float = 10.5,     # 연 기대 자본수익률 (%)
    annual_dividend_yield: float = 3.2,   # 연 배당수익률 (%)
    years: int = 10,
    reinvest_dividend: bool = True,
    conservative_mode: bool = False,
    dividend_tax_rate: float = 0.0
) -> dict:
    """
    미래 10년 정기 적립식 복리 성장 & 월 배당금 현금흐름 시뮬레이터
    (보수적 시나리오: 수익률 -2.0%p 보정 + 배당소득세 15.4% 및 환전·매매 마찰 반영 가능)
    """
    eff_growth = max(1.0, annual_growth_rate - 2.0) if conservative_mode else annual_growth_rate
    eff_div_tax = 0.154 if (conservative_mode and dividend_tax_rate == 0.0) else max(0.0, min(0.5, dividend_tax_rate))
    eff_div_yield = annual_dividend_yield * (1.0 - eff_div_tax)

    total_months = years * 12
    monthly_growth_r = (1.0 + eff_growth / 100.0) ** (1.0 / 12.0) - 1.0
    monthly_div_r = (eff_div_yield / 100.0) / 12.0

    curr_wealth = float(initial_capital)
    cum_principal = float(initial_capital)
    cum_dividend_earned = 0.0

    monthly_records = []
    yearly_summary = []

    milestones = {
        "월 배당 50만 원 달성": None,
        "월 배당 100만 원 달성": None,
        "월 배당 200만 원 달성": None,
        "월 배당 300만 원 달성": None,
        "월 배당 500만 원 달성": None,
        "총 자산 1억 원 달성": None,
        "총 자산 3억 원 달성": None,
        "총 자산 5억 원 달성": None,
        "총 자산 10억 원 달성": None
    }

    start_date = datetime.today()

    for m in range(1, total_months + 1):
        month_date = start_date + timedelta(days=m * 30.4)
        
        # 1. 월 정기 납입 원금 추가
        curr_wealth += monthly_contribution
        cum_principal += monthly_contribution

        # 2. 월 자본 수익
        growth_gain = curr_wealth * monthly_growth_r
        curr_wealth += growth_gain

        # 3. 월 배당금 수령
        div_income = curr_wealth * monthly_div_r
        cum_dividend_earned += div_income

        # 배당금 재투자 여부
        if reinvest_dividend:
            curr_wealth += div_income

        current_monthly_dividend_runrate = curr_wealth * (eff_div_yield / 100.0) / 12.0

        # 마일스톤 체크
        curr_years_passed = m / 12.0
        if current_monthly_dividend_runrate >= 500000 and milestones["월 배당 50만 원 달성"] is None:
            milestones["월 배당 50만 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if current_monthly_dividend_runrate >= 1000000 and milestones["월 배당 100만 원 달성"] is None:
            milestones["월 배당 100만 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if current_monthly_dividend_runrate >= 2000000 and milestones["월 배당 200만 원 달성"] is None:
            milestones["월 배당 200만 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if current_monthly_dividend_runrate >= 3000000 and milestones["월 배당 300만 원 달성"] is None:
            milestones["월 배당 300만 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if current_monthly_dividend_runrate >= 5000000 and milestones["월 배당 500만 원 달성"] is None:
            milestones["월 배당 500만 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"

        if curr_wealth >= 100000000 and milestones["총 자산 1억 원 달성"] is None:
            milestones["총 자산 1억 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if curr_wealth >= 300000000 and milestones["총 자산 3억 원 달성"] is None:
            milestones["총 자산 3억 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if curr_wealth >= 500000000 and milestones["총 자산 5억 원 달성"] is None:
            milestones["총 자산 5억 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"
        if curr_wealth >= 1000000000 and milestones["총 자산 10억 원 달성"] is None:
            milestones["총 자산 10억 원 달성"] = f"{curr_years_passed:.1f}년 후 ({month_date.strftime('%Y년 %m월')})"

        monthly_records.append({
            'month': m,
            'date': month_date.strftime('%Y-%m'),
            'wealth': curr_wealth,
            'principal': cum_principal,
            'profit': max(0.0, curr_wealth - cum_principal),
            'cum_dividend': cum_dividend_earned,
            'monthly_dividend': current_monthly_dividend_runrate
        })

        # 연 단위 요약
        if m % 12 == 0:
            y_num = m // 12
            cum_profit = curr_wealth - cum_principal
            yearly_summary.append({
                "경과 기간": f"{y_num}년차",
                "누적 납입 원금": f"{int(cum_principal):,}원",
                "누적 복리 수익": f"{int(cum_profit):,}원",
                "기말 총 평가 자산": f"{int(curr_wealth):,}원",
                "월 예상 배당금": f"월 {int(current_monthly_dividend_runrate):,}원",
                "연간 총 수령 배당금": f"연 {int(current_monthly_dividend_runrate * 12):,}원",
                "총 수익률(%)": f"{(cum_profit / cum_principal * 100):+.1f}%"
            })

    proj_df = pd.DataFrame(monthly_records)

    assumptions_note = (
        f"가정: 연 자본수익률 {eff_growth:.1f}% · 세후 실효배당률 {eff_div_yield:.2f}% "
        f"({'보수적 시나리오: 성장률 -2.0%p & 배당세 15.4% 반영' if conservative_mode else '기본 시나리오: 세전 명목 수익률 기준'}). "
        f"실제 운용 시 환율 변동·인플레이션·매매 수수료 마찰이 추가될 수 있습니다."
    )

    return {
        'initial_capital': initial_capital,
        'final_wealth': curr_wealth,
        'total_principal': cum_principal,
        'total_profit': curr_wealth - cum_principal,
        'total_dividend_earned': cum_dividend_earned,
        'final_monthly_dividend': curr_wealth * (eff_div_yield / 100.0) / 12.0,
        'final_annual_dividend': curr_wealth * (eff_div_yield / 100.0),
        'effective_growth_rate': eff_growth,
        'effective_div_yield': eff_div_yield,
        'assumptions_note': assumptions_note,
        'proj_df': proj_df,
        'yearly_summary': yearly_summary,
        'milestones': {k: v if v else "10년 초과 달성" for k, v in milestones.items()}
    }


def run_single_stock_backtest(
    ticker: str,
    period: str = "3y",
    initial_capital: float = 10000000.0,
    stop_loss_pct: float = 0.07,
    take_profit_trail: float = 0.15,
    select_mode: str = "",
    use_atr_sizing: bool = False,
    risk_budget_pct: float = 0.01,
    df_override: pd.DataFrame = None
) -> dict:
    """
    개별 종목 기술적 SEPA VCP 백테스트
    - MA150/MA200 최소 150일/200일 정합 정렬 (데이터 부족 시 안전 축소)
    - 시가 갭다운 손절 시 실제 갭 체결가 손실률 기록 + 구조적 50일선 이탈 이중 손절
    - ATR 기반 리스크 예산 포지션 사이징 보조 옵션 지원
    """
    search_ticker = clean_ticker(ticker, select_mode)
    stock_name = NAME_DICT.get(ticker, ticker)

    if df_override is not None:
        df = df_override.copy()
    else:
        try:
            tk = yf.Ticker(search_ticker)
            df = tk.history(period=period)
            if df is None or df.empty or len(df) < 60:
                return None
        except Exception:
            return None

    df = df.dropna(subset=['Open', 'High', 'Low', 'Close', 'Volume']).copy().sort_index()
    if len(df) < 60:
        return None

    n_bars = len(df)
    has_full_ma200 = n_bars >= 210
    ma150_min_p = 150 if has_full_ma200 else max(50, min(150, n_bars // 2))
    ma200_min_p = 200 if has_full_ma200 else max(60, min(200, int(n_bars * 0.7)))
    start_idx = 200 if has_full_ma200 else ma200_min_p

    df['MA20'] = df['Close'].rolling(20, min_periods=20).mean()
    df['MA50'] = df['Close'].rolling(50, min_periods=50).mean()
    df['MA150'] = df['Close'].rolling(150, min_periods=ma150_min_p).mean()
    df['MA200'] = df['Close'].rolling(200, min_periods=ma200_min_p).mean()

    high_low = df['High'] - df['Low']
    high_cp = np.abs(df['High'] - df['Close'].shift())
    low_cp = np.abs(df['Low'] - df['Close'].shift())
    df['ATR'] = pd.concat([high_low, high_cp, low_cp], axis=1).max(axis=1).rolling(14, min_periods=5).mean()

    in_position = False
    entry_date = None
    entry_idx = 0
    entry_price = 0.0
    entry_cost_total = 0.0
    shares = 0
    cash = float(initial_capital)
    trade_logs = []
    gap_stop_count = 0

    dates = df.index
    opens = df['Open'].values
    closes = df['Close'].values
    lows = df['Low'].values
    ma20s = df['MA20'].values
    ma50s = df['MA50'].values
    ma150s = df['MA150'].values
    ma200s = df['MA200'].values
    atrs = df['ATR'].values
    portfolio_values = []

    tp_label = f"+{take_profit_trail*100:.0f}% 도달 후 20일선 이탈"

    for i in range(start_idx, n_bars):
        dt = dates[i]
        curr_open = float(opens[i])
        curr_close = float(closes[i])
        curr_low = float(lows[i])
        ma20 = ma20s[i]
        ma50 = ma50s[i]
        ma150 = ma150s[i]
        ma200 = ma200s[i]
        curr_atr = float(atrs[i]) if pd.notna(atrs[i]) else curr_close * 0.02

        if in_position:
            stop_trigger = entry_price * (1.0 - stop_loss_pct)
            unr_ret = (curr_close - entry_price) / entry_price if entry_price > 0 else 0.0

            # 1) 시가 갭다운 손절 (실제 시가 체결 반영)
            if curr_open <= stop_trigger:
                fill_p = curr_open
                proceeds = shares * fill_p * 0.998
                cash += proceeds
                actual_ret = ((proceeds - entry_cost_total) / entry_cost_total) * 100.0 if entry_cost_total > 0 else -stop_loss_pct * 100.0
                gap_stop_count += 1
                trade_logs.append({
                    '진입일': entry_date.strftime('%Y-%m-%d'),
                    '청산일': dt.strftime('%Y-%m-%d'),
                    '보유일수': int(i - entry_idx),
                    '매수가': round(entry_price, 2),
                    '매도가': round(fill_p, 2),
                    '수익률(%)': round(actual_ret, 2),
                    '익절기준': tp_label,
                    '청산사유': f"🚨 갭다운 손절 (기준 -{stop_loss_pct*100:.0f}% → 실체결 {actual_ret:+.1f}%)"
                })
                in_position = False
                shares = 0
            # 2) 장중 저가 손절 트리거 터치
            elif curr_low <= stop_trigger:
                fill_p = stop_trigger
                proceeds = shares * fill_p * 0.998
                cash += proceeds
                actual_ret = ((proceeds - entry_cost_total) / entry_cost_total) * 100.0 if entry_cost_total > 0 else -stop_loss_pct * 100.0
                trade_logs.append({
                    '진입일': entry_date.strftime('%Y-%m-%d'),
                    '청산일': dt.strftime('%Y-%m-%d'),
                    '보유일수': int(i - entry_idx),
                    '매수가': round(entry_price, 2),
                    '매도가': round(fill_p, 2),
                    '수익률(%)': round(actual_ret, 2),
                    '익절기준': tp_label,
                    '청산사유': f"🚨 손절매 (-{stop_loss_pct*100:.0f}% 트리거 | 실체결 {actual_ret:+.1f}%)"
                })
                in_position = False
                shares = 0
            # 3) 구조적 이탈 (50일선 종가 하회, 익절 기준 미도달 상태)
            elif pd.notna(ma50) and curr_close < float(ma50) and unr_ret < take_profit_trail:
                fill_p = curr_close
                proceeds = shares * fill_p * 0.998
                cash += proceeds
                actual_ret = ((proceeds - entry_cost_total) / entry_cost_total) * 100.0 if entry_cost_total > 0 else unr_ret * 100.0
                trade_logs.append({
                    '진입일': entry_date.strftime('%Y-%m-%d'),
                    '청산일': dt.strftime('%Y-%m-%d'),
                    '보유일수': int(i - entry_idx),
                    '매수가': round(entry_price, 2),
                    '매도가': round(fill_p, 2),
                    '수익률(%)': round(actual_ret, 2),
                    '익절기준': tp_label,
                    '청산사유': f"⚠️ 50일선 구조적 이탈 (실체결 {actual_ret:+.1f}%)"
                })
                in_position = False
                shares = 0
            # 4) 트레일링 익절 (목표 수익률 도달 + 20일선 이탈)
            elif pd.notna(ma20) and curr_close < float(ma20) and unr_ret >= take_profit_trail:
                fill_p = curr_close
                proceeds = shares * fill_p * 0.998
                cash += proceeds
                actual_ret = ((proceeds - entry_cost_total) / entry_cost_total) * 100.0 if entry_cost_total > 0 else unr_ret * 100.0
                trade_logs.append({
                    '진입일': entry_date.strftime('%Y-%m-%d'),
                    '청산일': dt.strftime('%Y-%m-%d'),
                    '보유일수': int(i - entry_idx),
                    '매수가': round(entry_price, 2),
                    '매도가': round(fill_p, 2),
                    '수익률(%)': round(actual_ret, 2),
                    '익절기준': tp_label,
                    '청산사유': f"💰 트레일링 익절 ({tp_label})"
                })
                in_position = False
                shares = 0
        else:
            if pd.notna(ma50) and pd.notna(ma150) and pd.notna(ma200):
                if curr_close > float(ma150) and curr_close > float(ma200) and float(ma50) > float(ma150):
                    max_shares = int((cash * 0.95) // (curr_close * 1.002))
                    if use_atr_sizing and max_shares > 0:
                        risk_amt = cash * float(risk_budget_pct)
                        stop_dist = max(curr_atr * 1.5, curr_close * stop_loss_pct)
                        atr_shares = int(risk_amt // (stop_dist * 1.002))
                        cand_shares = min(max_shares, max(1, atr_shares))
                    else:
                        cand_shares = max_shares

                    if cand_shares > 0:
                        in_position = True
                        entry_date = dt
                        entry_idx = i
                        entry_price = curr_close
                        shares = cand_shares
                        entry_cost_total = shares * entry_price * 1.002
                        cash -= entry_cost_total

        current_equity = cash + (shares * curr_close if in_position else 0.0)
        portfolio_values.append(current_equity)

    final_val = cash + (shares * float(closes[-1]) if in_position else 0.0)
    total_ret = ((final_val - initial_capital) / initial_capital) * 100.0

    total_days = (dates[-1] - dates[start_idx]).days if n_bars > start_idx else 365
    years = total_days / 365.25 if total_days > 0 else 1.0
    cagr = (((final_val / initial_capital) ** (1.0 / years)) - 1.0) * 100.0 if (years > 0 and final_val > 0) else total_ret

    eval_dates = dates[start_idx:]
    eq_series = pd.Series(portfolio_values, index=eval_dates) if len(portfolio_values) == len(eval_dates) else pd.Series(portfolio_values)
    eq_peak = eq_series.cummax()
    dd_series = (eq_series - eq_peak) / eq_peak * 100.0
    mdd = abs(float(dd_series.min())) if not dd_series.empty else 0.0

    bh_series = (pd.Series(closes[start_idx:], index=eval_dates) / closes[start_idx]) * initial_capital
    bh_ret = ((closes[-1] - closes[start_idx]) / closes[start_idx]) * 100.0

    equity_df = pd.DataFrame({
        'Strategy': eq_series,
        'BuyHold': bh_series
    })

    wins = [t['수익률(%)'] for t in trade_logs if t['수익률(%)'] > 0]
    losses = [abs(t['수익률(%)']) for t in trade_logs if t['수익률(%)'] < 0]
    total_trades = len(trade_logs)
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    avg_win = np.mean(wins) if wins else 0.0
    avg_loss = np.mean(losses) if losses else 1.0
    payoff_ratio = (avg_win / avg_loss) if avg_loss > 0 else 1.0

    return {
        'ticker': ticker,
        'stock_name': stock_name,
        'period': period,
        'total_return_pct': total_ret,
        'buyhold_return_pct': bh_ret,
        'cagr': cagr,
        'mdd': mdd,
        'win_rate': win_rate,
        'payoff_ratio': payoff_ratio,
        'total_trades': total_trades,
        'trade_count': total_trades,
        'gap_stop_count': gap_stop_count,
        'use_atr_sizing': use_atr_sizing,
        'take_profit_rule': tp_label,
        'ma200_warmup_complete': has_full_ma200,
        'limitations_notice': BACKTEST_LIMITATIONS_NOTICE,
        'equity_df': equity_df,
        'drawdown_series': dd_series,
        'trade_logs': trade_logs
    }

