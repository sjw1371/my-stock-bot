# -*- coding: utf-8 -*-
"""
test_quant_system.py
- strategy.py, portfolio_manager.py, stock_colab.py, backtest.py, ai_advisor.py, main.py 통합 검증 테스트
"""

import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
import numpy as np

from data_fetch import (
    DEFAULT_USD_KRW_RATE,
    clean_ticker,
    get_stock_name,
    is_krx_ticker_code
)
from strategy import (
    compute_dual_stop_loss,
    evaluate_trend_and_sepa,
    evaluate_fundamentals,
    calculate_portfolio_allocation,
    run_quant_scan_core,
    finalize_quant_allocation
)
import portfolio_manager
from stock_colab import JTI_Full_Market_Quant_System
from backtest import (
    run_single_stock_backtest,
    _simulate_rebalanced_returns,
    run_future_wealth_projection,
    check_theme_concentration
)
import ai_advisor
import main as cli_main


def _make_uptrend_df(n=240, start_px=100.0, end_px=160.0, tz=None, gap_down_last=False):
    dates = pd.date_range("2025-01-01", periods=n, freq="B", tz=tz)
    close = np.linspace(start_px, end_px, n)
    # 최근 10일 변동성 수축 + 거래량 배수 조건 부여
    open_p = close * 0.998
    high_p = close * 1.01
    low_p = close * 0.99
    vol = np.full(n, 100000.0)
    vol[-1] = 200000.0
    if gap_down_last:
        open_p[-1] = close[-2] * 0.85
        low_p[-1] = close[-2] * 0.83
        close[-1] = close[-2] * 0.84
    return pd.DataFrame({
        "Open": open_p,
        "High": high_p,
        "Low": low_p,
        "Close": close,
        "Volume": vol
    }, index=dates)


class TestQuantPipeline(unittest.TestCase):

    def test_fx_fallback_and_etf_names(self):
        self.assertEqual(DEFAULT_USD_KRW_RATE, 1350.0)
        self.assertEqual(clean_ticker("448290"), "448290.KS")
        self.assertEqual(clean_ticker("475720.KS"), "475720.KS")
        self.assertEqual(clean_ticker("0035T0"), "0035T0.KS")
        self.assertIn("SOL 미국배당다우존스", get_stock_name("448290"))
        self.assertIn("인컴", portfolio_manager.classify_asset_category("448290.KS", "SOL 미국배당다우존스"))
        self.assertIn("인컴", portfolio_manager.classify_asset_category("476760.KS", "ACE 미국30년국채액티브"))

    def test_strategy_dual_stop_loss_first_trigger(self):
        # 50일선(96)이 고정 -7%(93)보다 먼저 도달하는 경우
        d1 = compute_dual_stop_loss(curr_price=95.0, ref_price=100.0, ma50=96.0, pivot_low=94.0, fixed_stop_pct=0.07)
        self.assertTrue(d1["is_triggered"])
        self.assertTrue(d1["is_structural_triggered"])
        self.assertFalse(d1["is_fixed_triggered"])
        self.assertEqual(d1["effective_stop_price"], 96.0)
        self.assertIn("구조적 이탈", d1["active_rule"])

        # 고정 -7%(93)가 50일선(88)보다 먼저 도달하는 경우
        d2 = compute_dual_stop_loss(curr_price=92.5, ref_price=100.0, ma50=88.0, pivot_low=90.0, fixed_stop_pct=0.07)
        self.assertTrue(d2["is_triggered"])
        self.assertTrue(d2["is_fixed_triggered"])
        self.assertEqual(d2["effective_stop_price"], 93.0)
        self.assertIn("고정 -7%", d2["active_rule"])

    def test_strategy_weights_kelly_isolation_and_caps(self):
        rows = []
        sectors = ["Technology", "Financial Services", "Industrials", "Healthcare", "Energy"]
        for i in range(18):
            rows.append({
                "티커": f"T{i}",
                "종목명": f"종목{i}",
                "섹터": sectors[i % len(sectors)],
                "현재가": 100.0,
                "MA20": 98.0,
                "MA50": 95.0,
                "MA60": 94.0,
                "피벗거리(%)": 2.0,
                "피벗돌파율(%)": 1.0,
                "거래량배수": 1.8,
                "켈리비중": 0.40,  # 의도적으로 큰 값 (최종비중을 덮어쓰지 않아야 함)
                "템플릿_PASS여부": True,
                "피벗초입돌파": True,
                "피벗유효여부": True,
                "눌림목지지": False,
                "VCP수축": True,
                "거래량고갈": True,
                "단기과열여부": False,
                "트렌드_템플릿": "✅ PASS",
                "등급": "🟢 A+ (최우수)",
                "폴백여부": False,
                "실제조회": True
            })
        # 결측 비중/폴백 행 추가
        rows.append({
            "티커": "FB01", "종목명": "폴백종목", "섹터": "Other",
            "현재가": 150.0, "MA20": 155.0, "MA50": 156.0, "MA60": 158.0,
            "피벗거리(%)": -2.1, "피벗돌파율(%)": 0.0, "거래량배수": 1.0,
            "켈리비중": np.nan, "템플릿_PASS여부": False, "피벗초입돌파": False,
            "트렌드_템플릿": "⚠️ 6/8", "등급": "⚪ N/A", "폴백여부": True, "실제조회": False
        })
        df = pd.DataFrame(rows)

        # 하락장(🔴 OFF): 총 노출 <= 25%, 폴백 제외, Starter 캡 <= 5%
        off_df = calculate_portfolio_allocation(df, "🔴 OFF (하락장 경보)", capital=10000000, exchange_rate=1350.0)
        self.assertLessEqual(off_df["최종비중"].sum(), 0.25 + 1e-6)
        self.assertEqual(off_df[off_df["티커"] == "FB01"]["최종비중"].sum(), 0.0)
        self.assertTrue((off_df["최종비중"] <= 0.05).all())
        self.assertIn("진입구분", off_df.columns)
        self.assertIn("피라미딩_조건", off_df.columns)

        # 주의장(🟡 CAUTION): 총 노출 <= 50%
        caut_df = calculate_portfolio_allocation(df, "🟡 CAUTION", capital=10000000, exchange_rate=1350.0)
        self.assertLessEqual(caut_df["최종비중"].sum(), 0.50 + 1e-6)

        # 섹터별 합계 <= 35% 검증 (🟢 ON)
        on_df = calculate_portfolio_allocation(df, "🟢 ON", capital=10000000, exchange_rate=1350.0)
        sec_sums = on_df.groupby("섹터")["최종비중"].sum()
        self.assertTrue((sec_sums <= 0.35 + 1e-6).all())
        self.assertTrue((on_df["최종비중"] <= 0.05 + 1e-6).all())

    def test_sepa_timezone_alignment(self):
        df_kr = _make_uptrend_df(220, 50000.0, 80000.0, tz="Asia/Seoul")
        bm_us = pd.Series(np.linspace(2500.0, 2600.0, 220), index=pd.date_range("2025-01-01", periods=220, freq="B", tz="America/New_York"))
        res = evaluate_trend_and_sepa("005930.KS", df_kr, bm_us)
        self.assertTrue(res["c7"])
        self.assertIn("고정손절가", res)
        self.assertIn("구조적손절가", res)
        self.assertFalse(res["폴백여부"])

    def test_portfolio_manager_none_handling_and_currency(self):
        sample_p = {
            "accounts": {
                "일반계좌(해외)": {
                    "type": "단기퀀트스윙",
                    "cash_krw": None,
                    "cash_usd": 100.0,
                    "net_deposit": None,
                    "holdings": [
                        {"ticker": "V", "name": "비자", "shares": 4.0, "avg_price": 400.0, "target_weight": None, "dividend_yield": None, "asset_category": None},
                        {"ticker": "LOSER", "name": "손실주", "shares": 10.0, "avg_price": 100.0, "target_weight": 0.5, "dividend_yield": 0.0}
                    ]
                }
            },
            "asset_history": []
        }
        dates = pd.date_range("2025-01-01", periods=60, freq="B")
        raw_dl = pd.DataFrame({
            ("V", "Close"): np.full(60, 410.0),
            ("V", "Low"): np.full(60, 405.0),
            ("LOSER", "Close"): np.append(np.full(59, 102.0), [96.0]),  # 50일선(~101.9) 하회 (수익률 -4%, -7% 전 구조적 이탈!)
            ("LOSER", "Low"): np.append(np.full(59, 100.0), [95.5]),
        }, index=dates)
        raw_dl.columns = pd.MultiIndex.from_tuples(raw_dl.columns)

        with patch("portfolio_manager.fetch_live_exchange_rate", return_value=1350.0), \
             patch("portfolio_manager.yf.download", return_value=raw_dl):
            analysis = portfolio_manager.analyze_my_portfolio(sample_p)

        self.assertGreater(analysis["total_net_worth"], 0)
        all_h = analysis["all_holdings_df"]
        loser_row = all_h[all_h["티커"] == "LOSER"].iloc[0]
        self.assertTrue(bool(loser_row["손절발동여부"]))
        self.assertIn("구조", loser_row["진단상태"])

        orders = analysis["order_suggestions"]
        self.assertFalse(orders.empty)
        self.assertEqual(orders.iloc[0]["통화"], "USD")
        self.assertIn("$", orders.iloc[0]["현재가"])
        self.assertIn("$", orders.iloc[0]["주문금액"])

    def test_stock_colab_fallback_quarantine_and_no_hardcoded_pass(self):
        sys_obj = JTI_Full_Market_Quant_System("6. 직접입력", "BAD1,GOOD1", capital=10000000)
        sys_obj.market_status = "🟢 ON"
        sys_obj.pipeline_df = pd.DataFrame([
            sys_obj._get_fallback_data("BAD1"),
            {
                "티커": "GOOD1", "현재가": 100.0, "피벗거리(%)": 1.0,
                "승률": 0.55, "손익비": 1.5, "켈리비중": 0.25, "ATR": 2.0,
                "거래량배수": 1.8, "VCP패턴": True, "MA20": 99.0, "MA50": 95.0,
                "MA60": 94.0, "전저점20": 96.0, "트렌드_템플릿": "✅ PASS",
                "템플릿_PASS여부": True, "as_of": "2026-12-20", "데이터소스": "Close",
                "괴리플래그": False, "폴백여부": False
            }
        ])
        mock_tk_bad = MagicMock()
        mock_tk_bad.info = {}
        mock_tk_good = MagicMock()
        mock_tk_good.info = {"sector": "Industrials", "returnOnEquity": 0.22, "earningsGrowth": 0.25, "shortName": "Good Co"}

        with patch("stock_colab.yf.Ticker", side_effect=lambda s: mock_tk_bad if s == "BAD1" else mock_tk_good):
            sys_obj.stage3_fundamental_filter()

        bad_row = sys_obj.pipeline_df[sys_obj.pipeline_df["티커"] == "BAD1"].iloc[0]
        self.assertEqual(bad_row["등급"], "⚪ N/A")
        self.assertTrue(pd.isna(bad_row["ROE(%)"]))
        self.assertTrue(bool(bad_row["재무결측"]))

        res = sys_obj.stage4_5_execution_and_management()
        bad_alloc = res[res["티커"] == "BAD1"]
        if not bad_alloc.empty:
            self.assertEqual(bad_alloc.iloc[0]["최종비중(%)"], "0.0%")
            self.assertEqual(bad_alloc.iloc[0]["매수수량"], "0주")

    def test_backtest_ma200_warmup_and_gap_down_loss(self):
        # 220일 상승장 후 마지막 날 -16% 시가 갭다운 발생 시나리오
        df = _make_uptrend_df(220, 100.0, 200.0, gap_down_last=True)
        res = run_single_stock_backtest(
            ticker="AAPL",
            initial_capital=10000000.0,
            stop_loss_pct=0.07,
            use_atr_sizing=True,
            df_override=df
        )
        self.assertIsNotNone(res)
        self.assertTrue(res["ma200_warmup_complete"])
        self.assertGreaterEqual(res["gap_stop_count"], 1)
        gap_trades = [t for t in res["trade_logs"] if "갭다운" in t["청산사유"]]
        self.assertTrue(len(gap_trades) >= 1)
        # 고정 -7.0%가 아닌 실제 갭다운(-15% 이상) 손실률이 기록되어야 함
        self.assertLess(gap_trades[0]["수익률(%)"], -10.0)

        # 포트폴리오 리밸런싱·보수 시나리오·테마쏠림 체크
        idx = pd.date_range("2025-01-01", periods=90, freq="B")
        rets = pd.DataFrame({"SPY": 0.001, "SCHD": 0.0005, "QQQ": 0.0015, "MTUM": 0.001, "BTC-USD": 0.002}, index=idx)
        w = {"🌱 글로벌 코어 지수": 0.30, "🤖 테마 & 미래혁신": 0.40, "🚀 퀀트 스윙 & 모멘텀": 0.20, "💵 안전 현금": 0.10}
        r_m = _simulate_rebalanced_returns(rets, w, rebalance_freq="매월", friction_rate=0.0035)
        self.assertEqual(len(r_m), 90)
        tw = check_theme_concentration(w)
        self.assertTrue(tw["is_concentrated"])

        proj_base = run_future_wealth_projection(conservative_mode=False)
        proj_cons = run_future_wealth_projection(conservative_mode=True)
        self.assertLess(proj_cons["final_wealth"], proj_base["final_wealth"])

    def test_ai_advisor_models_and_cli_smoke(self):
        self.assertIn("gemini-2.5-flash", ai_advisor.GEMINI_MODELS)
        self.assertNotIn("gemini-3.8-flash", ai_advisor.GEMINI_MODELS)
        reply = ai_advisor.run_expert_quant_advisor(
            "이중 손절 위험 종목 점검",
            analysis={"total_net_worth": 1000000, "total_cost_basis": 1000000, "exchange_rate": DEFAULT_USD_KRW_RATE, "all_holdings_df": pd.DataFrame()},
            macro_summary={"market_score": 2.0, "vix": 20.0}
        )
        self.assertIn("이중 손절", reply)

        # main.py CLI table smoke
        sample_df = pd.DataFrame([{
            "순위": "1위", "티커": "005930", "종목명": "삼성전자", "섹터": "Technology",
            "트렌드_템플릿": "✅ PASS", "등급": "🟢 A (우량)", "현재가_표기": "73,000원",
            "최종비중(%)": "5.0%", "매수수량": "6주", "진입구분": "🟢 초기진입",
            "현재_단계": "3단계", "전략제언": "🔥 돌파"
        }])
        grid = cli_main.print_pretty_grid_table(sample_df)
        self.assertIn("삼성전자", grid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
