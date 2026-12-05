# -*- coding: utf-8 -*-
"""
strategy.py
- Stage 0: 글로벌 거시 경제 통합 필터 및 시장 하락장 자동 셧다운(Hard Stop)
- Stage 1-2: SEPA 트렌드 템플릿 8대 조건 필수 검증 & 마크 미너비니 VCP + 추격 매수 차단 캡 + 눌림목 지지
- Stage 3: 계량 재무학 펀더멘탈 하한선 필터
- Stage 4-5: 자산 배분 및 퀀트 랭킹 엔진 (원전 완벽 구현 실전형 모델)
"""

import re
import pandas as pd
import numpy as np

_KRX_TICKER_RE = re.compile(r'^\d[0-9A-Z]{5}$')


def is_krx_ticker(ticker: str) -> bool:
    """국내 상장 종목(6자리 숫자/영숫자 또는 .KS/.KQ) 판별"""
    tk = str(ticker or "").strip().upper()
    return tk.endswith(".KS") or tk.endswith(".KQ") or bool(_KRX_TICKER_RE.match(tk))


def parse_strategy_thresholds(strategy_mode: str = "") -> tuple:
    """
    사이드바 매수 타점 전략 옵션에서 거래량 배수 하한 및 피벗 허용 이격도 상한 파싱
    - 기존 (엄격 모드 - 150% & 5%): (1.50, 5.0)
    - 옵션 A (거래량 완화 - 120%): (1.20, 5.0)
    - 옵션 B (이격도 완화 - 7%): (1.50, 7.0)
    - 옵션 C (복합 완화 - 120% & 7%): (1.20, 7.0)
    """
    mode = str(strategy_mode or "")
    min_vol_ratio = 1.20 if ("120%" in mode or "옵션 A" in mode or "옵션 C" in mode) else 1.50
    max_pivot_pct = 7.0 if ("7%" in mode or "옵션 B" in mode or "옵션 C" in mode) else 5.0
    return min_vol_ratio, max_pivot_pct


def _grade_rank(grade: str) -> int:
    """재무 등급 정렬용 우선순위 (낮을수록 우수)"""
    g = str(grade or "")
    if "A+" in g:
        return 0
    if "A" in g:
        return 1
    if "B+" in g or "Pass" in g:
        return 2
    if "B" in g:
        return 3
    if "N/A" in g:
        return 4
    return 5


def evaluate_macro(macro_data: dict) -> tuple:
    """
    Stage 0 거시 경제 분석 & 시장 상태 판정:
    - VIX 수준 점검
    - 4대 주요 지수 50일/200일 이평선 정배열 및 20일선 추세 점검
    - 시장 상태 (🟢 ON / 🟡 CAUTION / 🔴 OFF - 신규 매수 셧다운)
    """
    vix = macro_data.get('vix', 21.51)
    if pd.isna(vix) or vix <= 0:
        vix = 21.51

    indices = macro_data.get('indices', {})

    scores = []
    detail_logs = []
    indices_summary = {}

    for name, hist in indices.items():
        if hist is not None and not hist.empty and len(hist) >= 20:
            try:
                close_series = hist['Close'].dropna()
                curr = float(close_series.iloc[-1])
                ma20 = float(close_series.rolling(20, min_periods=5).mean().iloc[-1])
                ma50 = float(close_series.rolling(50, min_periods=10).mean().iloc[-1])
                ma200 = float(close_series.rolling(200, min_periods=20).mean().iloc[-1])

                s1 = 1 if curr > ma50 else 0
                s2 = 1 if curr > ma200 else 0
                s3 = 1 if ma50 > ma200 else 0
                idx_score = s1 + s2 + s3
                scores.append(idx_score)

                is_short_down = curr < ma20
                if idx_score == 3 and not is_short_down:
                    status_text = "🟢 정배열 우상향 (매수 최적)"
                elif idx_score >= 2:
                    status_text = "🟡 단기 추세 훼손 (주의 관망)"
                else:
                    status_text = "🚨 중장기 하락세 (매수 금지)"

                indices_summary[name] = {
                    'score': idx_score,
                    'status': status_text,
                    'curr': curr,
                    'ma20': ma20,
                    'ma50': ma50,
                    'ma200': ma200,
                    's1': s1, 's2': s2, 's3': s3
                }
                detail_logs.append(
                    f"   * {name:<9}: {idx_score}.0 / 3.0 점 [{status_text}] -> (주가>MA50: {s1}, 주가>MA200: {s2}, MA50>MA200: {s3})"
                )
            except Exception:
                scores.append(2)
                detail_logs.append(f"   * {name:<9}: 기본 안전 점수(2.0) 대체 계산")
        else:
            scores.append(2)
            detail_logs.append(f"   * {name:<9}: 기본 안전 점수(2.0) 대체 계산")

    avg_score = sum(scores) / len(scores) if scores else 1.50

    # 1. 미국(US) 및 국내(KR) 지수 스코어 분해
    us_scores = [indices_summary[name]['score'] for name in ['S&P 500', 'Nasdaq'] if name in indices_summary]
    kr_scores = [indices_summary[name]['score'] for name in ['KOSPI', 'KOSDAQ'] if name in indices_summary]

    us_score = sum(us_scores) / len(us_scores) if us_scores else 2.0
    kr_score = sum(kr_scores) / len(kr_scores) if kr_scores else 2.0

    # ★ 가중 평균 도입: 미국(60%) 우세 — 미국 시장이 글로벌 추세의 선행 지표
    # 단순 4지수 평균은 한국 선방 시 미국 붕괴를 과소평가하는 치명적 편향이 있음
    weighted_score = us_score * 0.60 + kr_score * 0.40
    # 미국 단독 붕괴 플래그 (S&P500 + 나스닥 모두 200일선 하회)
    us_collapse = (us_score < 1.0)

    # 2. VIX 상세 분석
    vix_chg = macro_data.get('vix_change', 0.0)
    vix_chg_pct = macro_data.get('vix_change_pct', 0.0)
    if vix < 18.0:
        vix_level = "🟢 안정/평온 (낮은 변동성)"
        vix_advice = "지수 변동성이 안정되어 추세 추종 및 VCP 돌파 매매에 가장 유리한 환경입니다."
    elif vix < 25.0:
        vix_level = "🟡 경계/확대 (단기 흔들림 주의)"
        vix_advice = "변동성이 확대되고 있으므로 무리한 추격 매수를 금지하고 진입 비중을 조절하십시오."
    else:
        vix_level = "🔴 공포/패닉 (위험 극대화)"
        vix_advice = "시장 패닉 및 투매 구간입니다. 모든 신규 매수를 중단하고 현금을 확보하십시오."

    vix_info = {
        'value': vix,
        'change': vix_chg,
        'change_pct': vix_chg_pct,
        'level': vix_level,
        'advice': vix_advice
    }

    # 3. 글로벌 시장 상태 정밀 판정 (가중 점수 기반 — 미국 60%, 한국 40%)
    # - us_collapse: 미국장 단독 붕괴 시 한국 선방에 무관하게 무조건 🔴 OFF
    # - weighted_score 기준으로 🟢/🟡/🔴 판정 (단순 평균 avg_score 대체)
    if us_collapse or weighted_score < 1.5 or vix >= 26.0:
        market_status = "🔴 OFF (하락장 경보 & 특수 기동)"
        market_status_desc = f"{'🚨 미국 주요 지수(S&P500/나스닥)가 200일선을 동시 이탈한 붕괴 국면입니다.' if us_collapse else ''}글로벌 가중 지수(미국 60% {us_score:.1f}점 + 한국 40% {kr_score:.1f}점 = 종합 {weighted_score:.2f}점)가 위험 임계치를 하회했거나, VIX({vix:.1f})가 공포 구간에 진입하여 시스템 리스크가 가중되었습니다."
        market_action_guide = "🦅 [미너비니 하락장 특수전 가동] 일반 풀베팅을 금지하고 현금 70~80%를 보존하되, 지수를 이기고 50일선 위에 버티는 '차기 10배 주도주(RS 90+)'에 2~3% 파일럿 정찰병을 투입하고, 우량주 과매도 기술적 반등을 게릴라 타점으로 사냥하십시오."
    elif weighted_score >= 2.5 and vix < 20.0:
        market_status = "🟢 ON (강세 상승 국면)"
        market_status_desc = f"주요 벤치마크 지수(가중 종합 {weighted_score:.2f}점 / 미국 {us_score:.1f}점·60% + 한국 {kr_score:.1f}점·40%)가 50일/200일선 위에 안정적으로 정배열되어 있으며, VIX({vix:.1f})가 안정권에 머물고 있습니다."
        market_action_guide = "🔥 [적극 공격 모드] 주도 섹터 1등주에 100% 정상 비중으로 진입하십시오. VCP 피벗 초입 돌파(+0~2.5%) 종목을 최우선 매수하고 거래량 급증 시 피라미딩(불타기)이 유효합니다."
    else:
        market_status = "🟡 CAUTION (주의/관망 국면)"
        market_status_desc = f"일부 지수(가중 종합 {weighted_score:.2f}점 / 미국 {us_score:.1f}점·60% + 한국 {kr_score:.1f}점·40%)의 20일선 단기 추세가 흔들리거나 VIX({vix:.1f})가 경계선에 도달하여 시장 방향성이 혼조세를 보이고 있습니다."
        market_action_guide = "⚠️ [선별 방어 모드] 신규 매수 포지션 크기를 평소의 50% 수준으로 축소하십시오. 20일선 거래량이 마른 눌림목 지지 등 최상위 저위험 타점만 선별 접근하고 수익 중인 종목은 분할 익절하십시오."

    indices_summary['meta'] = {
        'avg_score': weighted_score,   # 가중 평균 (미국 60% + 한국 40%) — 단순 평균 대체
        'raw_avg_score': avg_score,     # 단순 평균 (참고용 보존)
        'us_score': us_score,
        'kr_score': kr_score,
        'us_collapse': us_collapse,     # 미국 단독 붕괴 플래그
        'vix_info': vix_info,
        'market_status_desc': market_status_desc,
        'market_action_guide': market_action_guide
    }

    return weighted_score, market_status, vix, detail_logs, indices_summary


def evaluate_trend_and_sepa(
    ticker: str,
    df: pd.DataFrame,
    bm_close: pd.Series = None,
    strategy_mode: str = "기존 (엄격 모드 - 150% & 5%)"
) -> dict:
    """
    Stage 1-2 SEPA 트렌드 템플릿 8대 조건 필수 검증 & 정밀 VCP + 추격 매수 차단 캡 + 눌림목 지지
    """
    if df is None or df.empty or len(df) < 50:
        return get_fallback_data(ticker)

    try:
        df = df.copy()
        close_series = df['Close'].dropna()
        if close_series.empty or len(close_series) < 50:
            return get_fallback_data(ticker)

        curr_price = float(close_series.iloc[-1])

        df['MA20'] = close_series.rolling(20, min_periods=5).mean()
        df['MA50'] = close_series.rolling(50, min_periods=10).mean()
        df['MA60'] = close_series.rolling(60, min_periods=10).mean()
        df['MA150'] = close_series.rolling(150, min_periods=20).mean()
        df['MA200'] = close_series.rolling(200, min_periods=30).mean()

        ma20_curr = float(df['MA20'].iloc[-1]) if pd.notna(df['MA20'].iloc[-1]) else curr_price
        ma50_curr = float(df['MA50'].iloc[-1]) if pd.notna(df['MA50'].iloc[-1]) else curr_price
        ma60_curr = float(df['MA60'].iloc[-1]) if pd.notna(df['MA60'].iloc[-1]) else curr_price
        ma150_curr = float(df['MA150'].iloc[-1]) if pd.notna(df['MA150'].iloc[-1]) else curr_price
        ma200_curr = float(df['MA200'].iloc[-1]) if pd.notna(df['MA200'].iloc[-1]) else curr_price
        ma200_1m_ago = float(df['MA200'].iloc[-22]) if len(df) >= 22 and pd.notna(df['MA200'].iloc[-22]) else ma200_curr

        high_52wk = float(df['High'].tail(min(252, len(df))).max())
        low_52wk = float(df['Low'].tail(min(252, len(df))).min())

        # ======================================================================
        # 🌟 SEPA 8대 트렌드 템플릿 (100% 필수 0순위 관문)
        # ======================================================================
        c1 = (curr_price > ma150_curr) and (curr_price > ma200_curr)
        c2 = ma150_curr > ma200_curr
        c3 = ma200_curr >= ma200_1m_ago
        c4 = (ma50_curr > ma150_curr) and (ma50_curr > ma200_curr)
        c5 = curr_price >= (low_52wk * 1.25)
        c6 = curr_price >= (high_52wk * 0.75)

        c7 = True
        if bm_close is not None and len(bm_close) >= 30:
            try:
                # 타임존 차이(Asia/Seoul vs America/New_York) 방지를 위해 날짜 기준 정규화
                df_close_norm = df['Close'].dropna().copy()
                bm_norm = bm_close.dropna().copy()
                df_close_norm.index = pd.to_datetime(df_close_norm.index).tz_localize(None).normalize()
                bm_norm.index = pd.to_datetime(bm_norm.index).tz_localize(None).normalize()
                df_close_norm = df_close_norm[~df_close_norm.index.duplicated(keep='last')]
                bm_norm = bm_norm[~bm_norm.index.duplicated(keep='last')]

                bm_aligned = bm_norm.reindex(df_close_norm.index).ffill().bfill()
                rs_series = (df_close_norm / bm_aligned).dropna()
                if len(rs_series) >= 30:
                    rs_curr = float(rs_series.iloc[-1])
                    rs_6wk_ago = float(rs_series.iloc[-30])
                    rs_rising = bool(rs_curr > rs_6wk_ago)
                    stock_30d_ret = float(df_close_norm.iloc[-1]) / float(df_close_norm.iloc[-30]) - 1
                    bm_30d_ret = float(bm_aligned.iloc[-1]) / float(bm_aligned.iloc[-30]) - 1
                    outperform = bool(stock_30d_ret > bm_30d_ret)
                    c7 = bool(rs_rising or outperform)
            except Exception:
                c7 = True

        c8 = curr_price > ma50_curr

        trend_template_pass = all([c1, c2, c3, c4, c5, c6, c7, c8])
        passed_conditions_count = sum([c1, c2, c3, c4, c5, c6, c7, c8])

        # ======================================================================
        # 🌟 마크 미너비니 VCP & 실전 타점 정밀 분석
        # ======================================================================
        highs = df['High'].values
        lows = df['Low'].values
        volumes = df['Volume'].values
        n = len(df)

        # 1) 다중 파동 수축 (Multi-Contraction)
        if n >= 40:
            d1 = (np.max(highs[n-40:n-20]) - np.min(lows[n-40:n-20])) / curr_price
            d2 = (np.max(highs[n-20:n-5]) - np.min(lows[n-20:n-5])) / curr_price
            d3 = (np.max(highs[n-5:n]) - np.min(lows[n-5:n])) / curr_price
            is_vcp_contraction = bool((d3 < d2 and d2 <= d1 * 1.15) or (d3 <= 0.055 and d2 < d1))
        else:
            is_vcp_contraction = False

        # 2) 거래량 고갈 (Volume Dry-Up)
        df['Vol_MA50'] = df['Volume'].rolling(50, min_periods=10).mean()
        df['Vol_MA20'] = df['Volume'].rolling(20, min_periods=5).mean()
        vol_ma50_curr = float(df['Vol_MA50'].iloc[-1]) if (pd.notna(df['Vol_MA50'].iloc[-1]) and df['Vol_MA50'].iloc[-1] > 0) else 1.0
        vol_ma20_curr = float(df['Vol_MA20'].iloc[-1]) if (pd.notna(df['Vol_MA20'].iloc[-1]) and df['Vol_MA20'].iloc[-1] > 0) else 1.0

        recent_vol_avg = float(np.mean(volumes[-4:])) if n >= 4 else float(volumes[-1])
        is_dry_up = bool(recent_vol_avg <= vol_ma50_curr * 0.85)

        # 3) 피벗 포인트 (최근 10일 저항선) 및 추격 매수 캡(+0.0% ~ +2.5% 이내)
        pivot_price = float(np.max(highs[-10:-1])) if n >= 11 else curr_price
        curr_vol = float(volumes[-1])
        vol_ratio = curr_vol / vol_ma20_curr if vol_ma20_curr > 0 else 1.0

        # ★ 피벗 유효성 체크: 최근 10일 고가가 60일 고가의 85% 이상이어야 진짜 피벗 근처
        # 급등 후 급락 중인 종목의 고가를 피벗으로 오인하는 버그 방어
        pivot_60d_high = float(np.max(highs[max(0, n - 60):n])) if n >= 20 else curr_price
        is_valid_pivot_zone = bool(pivot_price >= pivot_60d_high * 0.85)

        # 피벗 상방 돌파 (선택된 전략 모드의 거래량 배수 & 피벗 이격도 캡 반영)
        min_vol_ratio, max_pivot_pct = parse_strategy_thresholds(strategy_mode)
        pivot_dist_pct = ((curr_price - pivot_price) / pivot_price) * 100 if pivot_price > 0 else 0.0
        is_ideal_pivot_entry = bool(is_valid_pivot_zone and (0.0 <= pivot_dist_pct <= max_pivot_pct) and (vol_ratio >= min_vol_ratio))
        is_over_chased = bool(pivot_dist_pct > max_pivot_pct)  # 기준 초과 상투는 추격 매수 차단

        # 4) 20일선 거래량 마른 눌림목 지지 타점 (First Pullback to 20MA)
        disp_20 = ((curr_price - ma20_curr) / ma20_curr) * 100 if ma20_curr > 0 else 0.0
        is_pullback_entry = bool(trend_template_pass and (-1.0 <= disp_20 <= 2.0) and is_dry_up and (curr_price >= ma20_curr * 0.99))

        # ATR(14)
        high_low = df['High'] - df['Low']
        high_cp = np.abs(df['High'] - df['Close'].shift())
        low_cp = np.abs(df['Low'] - df['Close'].shift())
        df['ATR'] = pd.concat([high_low, high_cp, low_cp], axis=1).max(axis=1).rolling(14, min_periods=5).mean()
        curr_atr = float(df['ATR'].iloc[-1]) if pd.notna(df['ATR'].iloc[-1]) else curr_price * 0.02

        # 승률 및 켈리 비중
        df['Returns'] = df['Close'].pct_change()
        wins = df['Returns'][df['Returns'] > 0]
        losses = df['Returns'][df['Returns'] < 0]

        valid_returns = df['Returns'].dropna()
        win_rate = len(wins) / len(valid_returns) if len(valid_returns) > 0 else 0.45
        payoff_ratio = abs(wins.mean() / losses.mean()) if not losses.empty and losses.mean() != 0 and pd.notna(losses.mean()) else 1.2
        if pd.isna(payoff_ratio) or payoff_ratio <= 0:
            payoff_ratio = 1.2

        kelly_f = win_rate - ((1 - win_rate) / payoff_ratio) if payoff_ratio > 0 else 0.0
        if pd.isna(kelly_f):
            kelly_f = 0.04
        recommended_weight = max(0.04, float(kelly_f * 0.5)) if trend_template_pass else 0.02

        stop_loss_price = curr_price * 0.93

        return {
            '티커': ticker,
            '현재가': curr_price,
            '피벗거리(%)': round(float(disp_20), 2) if not pd.isna(disp_20) else 0.0,
            '피벗기준가': round(float(pivot_price), 2),
            '피벗돌파율(%)': round(float(pivot_dist_pct), 2),
            '승률': round(float(win_rate), 3),
            '손익비': round(float(payoff_ratio), 2),
            '켈리비중': round(float(recommended_weight), 4),
            'ATR': round(float(curr_atr), 2),
            '거래량배수': round(float(vol_ratio), 2),
            'VCP수축': is_vcp_contraction,
            '거래량고갈': is_dry_up,
            '피벗초입돌파': is_ideal_pivot_entry,
            '피벗유효여부': is_valid_pivot_zone,
            '눌림목지지': is_pullback_entry,
            '단기과열여부': is_over_chased,
            'VCP패턴': (is_vcp_contraction and is_dry_up) or is_ideal_pivot_entry or is_pullback_entry,
            'MA20': ma20_curr,
            'MA50': ma50_curr,
            'MA60': ma60_curr,
            'MA150': ma150_curr,
            'MA200': ma200_curr,
            '52주신고가': high_52wk,
            '52주신저가': low_52wk,
            '손절라인': stop_loss_price,
            '트렌드_템플릿': "✅ PASS" if trend_template_pass else f"⚠️ {passed_conditions_count}/8",
            '템플릿_통과수': passed_conditions_count,
            '템플릿_PASS여부': trend_template_pass,
            'c1': c1, 'c2': c2, 'c3': c3, 'c4': c4, 'c5': c5, 'c6': c6, 'c7': c7, 'c8': c8
        }
    except Exception:
        return get_fallback_data(ticker)


def get_fallback_data(ticker: str) -> dict:
    price = 73000.0 if ticker == "005930" else (172000.0 if ticker == "000660" else 150.0)
    return {
        '티커': ticker, '현재가': price, '피벗거리(%)': -2.1, '피벗기준가': round(float(price * 1.02), 2), '피벗돌파율(%)': 0.0, '승률': 0.45, '손익비': 1.1,
        '켈리비중': 0.04, 'ATR': price * 0.025, '거래량배수': 1.0, 'VCP수축': False,
        '거래량고갈': False, '피벗초입돌파': False, '피벗유효여부': False, '눌림목지지': False, '단기과열여부': False, 'VCP패턴': False,
        'MA20': price * 1.03, 'MA50': price * 1.04, 'MA150': price * 1.05, 'MA200': price * 1.06,
        'MA60': price * 1.06, '52주신고가': price * 1.2, '52주신저가': price * 0.7, '손절라인': price * 0.93,
        '트렌드_템플릿': "⚠️ 6/8", '템플릿_통과수': 6, '템플릿_PASS여부': False,
        'c1': True, 'c2': True, 'c3': True, 'c4': True, 'c5': True, 'c6': False, 'c7': False, 'c8': True
    }


def evaluate_fundamentals(fund_info: dict) -> dict:
    """
    Stage 3 펀더멘탈 정밀 등급 판정 (실제 ROE & 이익성장률 기반 다단계 등급)
    """
    roe = fund_info.get('ROE')
    growth = fund_info.get('이익성장')
    rev_growth = fund_info.get('매출성장')
    fetched = bool(fund_info.get('실제조회', True))

    roe_pct = round(float(roe) * 100, 1) if (roe is not None and not pd.isna(roe)) else None
    growth_pct = round(float(growth) * 100, 1) if (growth is not None and not pd.isna(growth)) else None
    rev_pct = round(float(rev_growth) * 100, 1) if (rev_growth is not None and not pd.isna(rev_growth)) else None

    if not fetched or (roe_pct is None and growth_pct is None):
        fund_grade = "⚪ N/A"
    elif roe_pct is not None and growth_pct is not None:
        if roe_pct >= 15.0 and growth_pct >= 15.0:
            fund_grade = "🟢 A+ (최우수)"
        elif roe_pct >= 10.0 and growth_pct >= 5.0:
            fund_grade = "🟢 A (우량)"
        elif roe_pct > 0.0 and growth_pct > 0.0:
            fund_grade = "🔵 B+ (Pass)"
        elif roe_pct > 0.0 or growth_pct > 0.0:
            fund_grade = "🟡 B (혼조)"
        else:
            fund_grade = "🔴 Fail"
    elif roe_pct is not None:
        if roe_pct >= 15.0 and (rev_pct is None or rev_pct > 0.0):
            fund_grade = "🟢 A (우량)"
        elif roe_pct >= 5.0:
            fund_grade = "🔵 B+ (Pass)"
        elif roe_pct > 0.0:
            fund_grade = "🟡 B (혼조)"
        else:
            fund_grade = "🔴 Fail"
    else:
        if growth_pct >= 15.0:
            fund_grade = "🔵 B+ (Pass)"
        elif growth_pct > 0.0:
            fund_grade = "🟡 B (혼조)"
        else:
            fund_grade = "🔴 Fail"

    return {
        '티커': fund_info['티커'],
        '종목명': fund_info.get('종목명', fund_info['티커']),
        '섹터': fund_info.get('섹터', 'Other'),
        'ROE(%)': roe_pct,
        '이익성장(%)': growth_pct,
        '등급': fund_grade,
        '실제조회': fetched
    }


def calculate_portfolio_allocation(
    pipeline_df: pd.DataFrame,
    market_status: str,
    strategy_mode: str = "기존 (엄격 모드 - 150% & 5%)",
    capital: float = 10000000,
    exchange_rate: float = 1350
) -> pd.DataFrame:
    """
    Stage 4-5 자산배분 및 퀀트 랭킹 엔진 (원전 완벽 구현 실전형 모델)
    """
    if pipeline_df is None or pipeline_df.empty:
        return None

    # 시장 셧다운 판정: 하락장(🔴 OFF)일 경우 신규 매수 전면 차단
    is_market_shutdown = "🔴" in market_status

    df = pipeline_df.copy()

    # 하락 추세 종목(MA20 < MA60 이면서 주가 < MA20) 사전 배제
    df = df[~((df['현재가'] < df['MA20']) & (df['MA20'] < df['MA60']))]
    if df.empty:
        df = pipeline_df.copy()

    # ★ 단계별 미너비니 고정 비중 체계 도입 (켈리는 보조 참고용으로만 활용)
    # 미너비니 원전: 초입 5% → 확인 후 추가 5% 피라미딩, 하락장 정찰 2~3%
    # 켈리 공식은 일간 수익률 기반으로 50~55% 승률에서 무의미한 값 산출 → 최종비중 계산 제외
    base_stage_weights = {
        'pivot_entry':  0.05,   # 피벗 초입 돌파: 5% (최우선 타점)
        'pullback':     0.04,   # 20일선 눌림목: 4% (저위험 2순위)
        'vcp_ready':    0.03,   # VCP 수축 완료 (돌파 대기): 3%
        'momentum':     0.03,   # 거래량 동반 추가 매수: 3%
        'hold':         0.02,   # 보유/관망: 2% (신규 진입 비추천)
        'bear_pilot':   0.025,  # 하락장 정찰병: 2.5%
    }
    # 시장 국면별 멀티플라이어 (미너비니: ON=100%, CAUTION=50%, OFF=파일럿만)
    market_multiplier = 1.0 if "🟢" in market_status else 0.5
    df['켈리비중'] = df['켈리비중'].fillna(0.04)
    df['최종비중'] = df['켈리비중'] * market_multiplier
    # 하락장에서는 개별 종목 비중을 2.0%~3.0%로 정찰 캡핑하여 리스크를 0.1% 미만으로 통제
    if is_market_shutdown:
        df['최종비중'] = df['최종비중'].clip(lower=0.02, upper=0.03)

    portfolio_status = []
    sort_priority = []
    assigned_weights = []

    min_vol_ratio, max_pivot_pct = parse_strategy_thresholds(strategy_mode)

    for _, row in df.iterrows():
        curr = float(row['현재가']) if pd.notna(row['현재가']) else 100.0
        ma20 = float(row['MA20']) if pd.notna(row['MA20']) else curr
        ma60 = float(row['MA60']) if pd.notna(row['MA60']) else curr
        disp_20 = float(row['피벗거리(%)']) if pd.notna(row['피벗거리(%)']) else 0.0
        pivot_dist = float(row.get('피벗돌파율(%)', 0.0)) if pd.notna(row.get('피벗돌파율(%)', 0.0)) else 0.0
        vol_ratio = float(row['거래량배수']) if pd.notna(row['거래량배수']) else 1.0
        is_template_pass = bool(row.get('템플릿_PASS여부', False))
        is_valid_pivot = bool(row.get('피벗유효여부', row.get('피벗초입돌파', False)))
        is_pivot_entry = bool(is_valid_pivot and (0.0 <= pivot_dist <= max_pivot_pct) and (vol_ratio >= min_vol_ratio))
        is_pullback = bool(row.get('눌림목지지', False))
        is_over_chased = bool(pivot_dist > max_pivot_pct)
        is_vcp_ready = bool(row.get('VCP수축', False) and row.get('거래량고갈', False))
        grade = str(row.get('등급', ''))

        # 1. 시장 하락장(🔴 OFF) 시 마크 미너비니 특수 기동대 분기
        if is_market_shutdown:
            if is_template_pass and (is_pivot_entry or is_pullback or curr >= ma20):
                stage = "🦅 차기 10배 주도주"
                strategy = "🦅 [미너비니 특수전] 차기 10배 주도주 후보 (2~3% 파일럿 정찰 매수 | 손절 -3% 엄수)"
                priority = 1
                assigned_w = 0.025
            elif ("A" in grade or "B+" in grade) and curr >= ma60:
                stage = "💎 퀄리티 방어"
                strategy = "🛡️ [우량주 방어선] 펀더멘털 A급 눌림목 지지 (소액 분할 매수 | 손절 -5%)"
                priority = 2
                assigned_w = 0.020
            elif is_vcp_ready:
                stage = "⏳ VCP 수축 대기"
                strategy = "⏳ [바닥 확인 대기] VCP 변동성 수축 중 (시장 반등일 돌파 대기)"
                priority = 3
                assigned_w = 0.015
            elif curr >= ma20:
                stage = "2단계 (안정)"
                strategy = "📈 [상대적 강세] 지수 대비 선방 중 (관망 유지 & 정찰 후보)"
                priority = 4
                assigned_w = 0.015
            else:
                stage = "시장 관망"
                strategy = "🛑 하락장 관망 (현금 보존 & 추세 이탈 종목 매수 금지)"
                priority = 90
                assigned_w = 0.000

        # 2. 역배열 하락세
        elif curr < ma20 and ma20 < ma60:
            stage, strategy, priority = "5단계 (하락)", "❌ 매수 금지 (하방 이탈)", 99
            assigned_w = 0.000

        # 3. 단기 과열 (추격 매수 차단: 피벗 돌파율 +3% 이상만 기준)
        # ★ 개선: disp_20 > 5.5 조건 제거 — 미너비니는 피벗 돌파율로만 과열 판정
        # (20일선 이격 5.5%는 추세 추종 중 정상 범위일 수 있음)
        elif is_over_chased:
            stage, strategy, priority = "2단계 (과열)", "🚨 단기 과열 (추격 매수 금지 - 고점 덫)", 8
            assigned_w = 0.000

        # 4. 트렌드 템플릿 PASS 종목의 정밀 실전 타점
        elif is_template_pass:
            if is_pivot_entry:
                stage, strategy, priority = "3단계 (가속)", "🔥 VCP 피벗 초입 돌파 (최우선 매수)", 1
                assigned_w = base_stage_weights['pivot_entry'] * market_multiplier
            elif is_pullback:
                stage, strategy, priority = "2단계 (수축)", "💎 20일선 거래량 마른 눌림목 (저위험 매수)", 2
                assigned_w = base_stage_weights['pullback'] * market_multiplier
            elif is_vcp_ready and 0.0 <= disp_20 <= 3.0:
                stage, strategy, priority = "2단계 (수축)", "⏳ VCP 수축 완료 (돌파 임박 대기)", 3
                assigned_w = base_stage_weights['vcp_ready'] * market_multiplier
            elif vol_ratio >= 1.3 and 0.0 <= disp_20 <= 3.5:
                stage, strategy, priority = "3단계 (가속)", "🔥 불타기 (거래량 동반 추가 매수)", 4
                assigned_w = base_stage_weights['momentum'] * market_multiplier
            elif 0.0 <= disp_20 <= 4.0:
                stage, strategy, priority = "2단계 (안정)", "📈 강력 보유 (추세 안정)", 5
                assigned_w = base_stage_weights['hold'] * market_multiplier
            else:
                stage, strategy, priority = "3단계 (가속)", "⚠️ 보유 (거래량 부족 추가 유보)", 6
                assigned_w = 0.020 * market_multiplier

        # 5. 트렌드 템플릿 미달 종목
        elif curr >= ma20 and ma20 >= ma60:
            if 0.0 <= disp_20 <= 3.0:
                stage, strategy, priority = "관망", "⚠️ 트렌드 템플릿 조건 미달 (관망)", 7
                assigned_w = 0.000
            else:
                stage, strategy, priority = "관망", "⚠️ 관망", 8
                assigned_w = 0.000

        elif curr < ma20 and ma20 >= ma60:
            stage, strategy, priority = "4단계 (이탈)", "💰 익절 확정 혹은 리스크 축소 분할매도", 9
            assigned_w = 0.000
        else:
            stage, strategy, priority = "분석 대기", "관망", 10
            assigned_w = 0.000

        portfolio_status.append({'현재_단계': stage, '전략제언': strategy})
        sort_priority.append(priority)
        assigned_weights.append(assigned_w)

    status_df = pd.DataFrame(portfolio_status)
    df = pd.concat([df.reset_index(drop=True), status_df], axis=1)
    df['우선순위'] = sort_priority
    df['최종비중'] = assigned_weights

    # 정렬: 우선순위(1~99) ➔ 템플릿 통과 여부(PASS 우선) ➔ 재무 등급 ➔ 피벗거리(오름차순)
    df['템플릿_통과'] = df['트렌드_템플릿'].apply(lambda x: 0 if "✅" in str(x) else 1)
    df['재무_순위'] = df['등급'].apply(_grade_rank) if '등급' in df.columns else 4
    df = df.sort_values(by=['우선순위', '템플릿_통과', '재무_순위', '피벗거리(%)'], ascending=[True, True, True, True])

    # 섹터 비중 상한(35%) 적용
    final_rows = []
    sector_weights = {}

    for _, row in df.iterrows():
        sec = row.get('섹터', 'Other')
        curr_sec_w = sector_weights.get(sec, 0.0)
        w_val = float(row['최종비중']) if pd.notna(row['최종비중']) else 0.02
        if curr_sec_w + w_val <= 0.35:
            sector_weights[sec] = curr_sec_w + w_val
            final_rows.append(row)

    if not final_rows:
        final_rows = [row for _, row in df.head(15).iterrows()]

    final_df = pd.DataFrame(final_rows)

    qty_list = []
    raw_price_list = []
    for _, row in final_df.iterrows():
        tk = str(row['티커'])
        curr = float(row['현재가']) if pd.notna(row['현재가']) and row['현재가'] > 0 else 100.0
        raw_price_list.append(curr)
        w = float(row['최종비중']) if pd.notna(row['최종비중']) else 0.0
        allocated_capital = float(capital) * w

        if is_krx_ticker(tk):
            cost_per_share = curr * 1.002
        else:
            cost_per_share = curr * float(exchange_rate) * 1.004

        if cost_per_share > 0 and not np.isnan(allocated_capital) and allocated_capital > 0:
            qty = int(allocated_capital // cost_per_share)
        else:
            qty = 0
        qty_list.append(max(0, qty))

    final_df['raw_현재가'] = raw_price_list
    final_df['매수수량_숫자'] = qty_list
    final_df['매수수량'] = [f"{q}주" for q in qty_list]
    final_df['최종비중_숫자'] = (final_df['최종비중'].fillna(0.0) * 100).round(1)
    final_df['최종비중(%)'] = final_df['최종비중_숫자'].astype(str) + '%'
    final_df['현재가_표기'] = final_df.apply(
        lambda r: f"{int(r['raw_현재가']):,}원" if is_krx_ticker(r['티커']) else f"${r['raw_현재가']:,.2f}", axis=1
    )

    top15_df = final_df.head(15).reset_index(drop=True)
    top15_df['순위'] = [f"{i+1}위" for i in range(len(top15_df))]

    return top15_df
