# -*- coding: utf-8 -*-
"""
main.py
- JTI 마크 미너비니 SEPA 트렌드 템플릿 & 정밀 VCP 퀀트 파이프라인 CLI 실행기
"""

import sys
import io
import re
import argparse
import pandas as pd
from datetime import datetime

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from data_fetch import (
    DEFAULT_USD_KRW_RATE,
    UNIVERSE_LIMITATIONS_NOTICE,
    fetch_live_exchange_rate
)
from strategy import (
    run_quant_scan_core,
    finalize_quant_allocation
)


def print_pretty_grid_table(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return "⚠️ 출력할 데이터가 없습니다."

    display_cols = ['순위', '티커', '종목명', '섹터', '트렌드_템플릿', '등급', '현재가_표기', '최종비중(%)', '매수수량', '진입구분', '현재_단계', '전략제언']
    cols_to_use = [c for c in display_cols if c in df.columns]
    rename_map = {'현재가_표기': '현재가'}
    show_df = df[cols_to_use].rename(columns=rename_map)

    headers = list(show_df.columns)

    def get_display_width(text):
        width = 0
        for char in str(text):
            if ord(char) > 127:
                width += 2
            else:
                width += 1
        return width

    col_widths = {}
    for col in headers:
        max_w = get_display_width(col)
        for val in show_df[col]:
            max_w = max(max_w, get_display_width(val))
        col_widths[col] = max_w + 2

    border_line = "+" + "+".join(["-" * col_widths[col] for col in headers]) + "+"
    lines = [border_line]

    header_row = "|"
    for col in headers:
        pad = col_widths[col] - get_display_width(col)
        header_row += f" {col}" + " " * (pad - 1) + "|"
    lines.append(header_row)
    lines.append(border_line)

    for _, row in show_df.iterrows():
        data_row = "|"
        for col in headers:
            val = str(row[col])
            val = re.sub(r'[^\w\s\$\%\,\.\-\+\(\)\:\!\?\️\💎\⚖️\🚨\📈\❌\✅\🔥\💰\🟢\🔵\🟡\🔴\⚪\🦅\🛡️\🚫\➕\👀\원\🛑\⏳]', '', val)
            pad = col_widths[col] - get_display_width(val)
            if col in ['현재가', '최종비중(%)', '매수수량', '순위']:
                data_row += " " * (pad - 1) + f"{val} |"
            else:
                data_row += f" {val}" + " " * (pad - 1) + "|"
        lines.append(data_row)

    lines.append(border_line)
    return "\n".join(lines)


def run_pipeline(
    select_mode: str = "3. 코스피",
    raw_input_tickers: str = "000660,005930",
    strategy_mode: str = "기존 (엄격 모드 - 150% & 5%)",
    capital: float = 10000000,
    exchange_rate: float = None
):
    if exchange_rate is None or exchange_rate <= 0:
        exchange_rate = fetch_live_exchange_rate()

    print("=" * 100)
    print(f"🚀 [JTI 마크 미너비니 SEPA 퀀트 파이프라인 가동] 시장: {select_mode} | 전략: {strategy_mode} | 자산: {capital:,.0f}원 | 환율: {exchange_rate:,.1f}원")
    print("=" * 100)

    print(f"\n🌐 [Step 1~4] 시장 스캔 · 국장/미장 분리 RS 벤치마크 · 병렬 펀더멘탈 분석 가동 (기준일: {datetime.now().strftime('%Y-%m-%d')})...")
    core_res = run_quant_scan_core(
        select_mode=select_mode,
        raw_input_tickers=raw_input_tickers,
        strategy_mode=strategy_mode
    )
    market_score = core_res['market_score']
    market_status = core_res['market_status']
    vix = core_res['vix']
    detail_logs = core_res['detail_logs']

    print("-" * 100)
    print(f" 📊 [Part 1] 글로벌 시장 종합 지수 스코어 : {market_score:.2f} / 3.00 마스터 필터 상태 -> {market_status}")
    print(f" 📉 [Part 2] VIX 공포 및 내재 변동성 지수 : {vix:.2f}")
    print(" 🌐 [Part 3] 4대 핵심 글로벌 벤치마크 지수별 정배열 추세 :")
    for log in detail_logs:
        print(log)
    print(f" 🔎 스캔 풀: 총 {len(core_res['tickers'])}개 종목 적재 완료")
    print("-" * 100)

    print(f"\n🎯 [Step 5 / Stage 4-5] 마크 미너비니 자산배분 엔진 가동 (전략: {strategy_mode})...")
    res = finalize_quant_allocation(
        core_res=core_res,
        strategy_mode=strategy_mode,
        capital=capital,
        exchange_rate=exchange_rate
    )
    final_portfolio = res.get('final_df')

    print("\n" + "=" * 120)
    print(f"🏆 JTI 마크 미너비니 퀀트 결과 보고서 [선택 시장: {select_mode} | 매수 전략: {strategy_mode}] (시장 환경: {market_status})")
    print("=" * 120)
    if final_portfolio is not None and not final_portfolio.empty:
        print(print_pretty_grid_table(final_portfolio))
    else:
        print("⚠️ 퀀트 필터 제약을 통과한 유효 종목이 존재하지 않습니다.")
    print("=" * 120)
    print(f"ℹ️ [유니버스 유의사항] {UNIVERSE_LIMITATIONS_NOTICE}")

    return final_portfolio


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="JTI True Minervini Quant System CLI")
    parser.add_argument("--market", type=str, default="3. 코스피", choices=["1. S&P500", "2. nasdaq", "3. 코스피", "4. 코스닥", "5. 전체", "6. 직접입력"], help="분석 대상 시장 지수")
    parser.add_argument("--tickers", type=str, default="000660,005930", help="직접 입력용 티커 풀 (콤마 구분)")
    parser.add_argument("--strategy", type=str, default="기존 (엄격 모드 - 150% & 5%)", help="매수 타점 전략")
    parser.add_argument("--capital", type=float, default=10000000, help="총 운용 자산 (원)")
    parser.add_argument("--exchange_rate", type=float, default=DEFAULT_USD_KRW_RATE, help="기준 환율 (원/달러)")

    args = parser.parse_args()

    try:
        run_pipeline(
            select_mode=args.market,
            raw_input_tickers=args.tickers,
            strategy_mode=args.strategy,
            capital=args.capital,
            exchange_rate=args.exchange_rate
        )
    except Exception as e:
        print(f"❌ [에러 리포트]: {e}")
        import traceback
        traceback.print_exc()
