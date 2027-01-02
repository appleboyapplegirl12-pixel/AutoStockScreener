#!/usr/bin/env python3
"""
港美股五維量價共振選股機械人 (HK & US 5-Dimension Volume-Price Resonance Screener)

核心五維篩選條件（最新一個交易日收市）：
1. 長線多頭趨勢：收市價 > EMA(50) 且 EMA(50) > SMA(200)
2. 價格上升動能：當日升幅 > 0%（收市價 > 昨日收市價），且收市價 > 開市價（陽燭）
3. 突破前高阻力：收市價 > 過去 20 個交易日（不含當日）的最高價
4. 機構放量異動：當日成交量 >= 過去 20 日平均成交量的 1.5 倍
5. 突破前縮量蓄勢（VCP）：突破前 3 個交易日的平均成交量 < 當時的 20 日平均成交量
"""

from __future__ import annotations

import argparse
import calendar
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone, timedelta
import html
import json
import logging
import math
import os
import random
import re
import sys
import tempfile
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from bs4 import BeautifulSoup
import numpy as np
import pandas as pd
import requests
import yfinance as yf

from quant_analytics import (
    backtest_five_dim_universe,
    backtest_hk_bear_breakdown_universe,
    check_earnings_crush_risk,
    compute_hv_and_atr,
    compute_iv_hv_assessment,
    compute_market_regime,
    compute_options_walls_and_max_pain,
    compute_relative_strength,
    evaluate_candle_and_extension,
    evaluate_option_quote,
    is_duplicate_trade_date,
    parse_iso_date,
    update_signal_history,
    us_market_today,
)


# ---------------------------------------------------------------------------
# Logging Setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("AutoStockScreener")

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

HKT = timezone(timedelta(hours=8))


# ---------------------------------------------------------------------------
# Curated Stock Lists (Primary HK Universe + US Fallback Universe)
# ---------------------------------------------------------------------------
# 涵蓋恒生指數、恒生科技指數、恒生國企指數及恒生綜合指數高流動性藍籌與中型股
HK_MAJOR_STOCKS: Dict[str, str] = {
    # 科技、互聯網及半導體
    "0700.HK": "騰訊控股",
    "9988.HK": "阿里巴巴-W",
    "3690.HK": "美團-W",
    "1810.HK": "小米集團-W",
    "9618.HK": "京東集團-SW",
    "9999.HK": "網易-S",
    "9888.HK": "百度集團-SW",
    "1024.HK": "快手-W",
    "9626.HK": "嗶哩嗶哩-W",
    "9961.HK": "攜程集團-S",
    "0780.HK": "同程旅行",
    "0981.HK": "中芯國際",
    "1347.HK": "華虹半導體",
    "0992.HK": "聯想集團",
    "2382.HK": "舜宇光學科技",
    "2018.HK": "瑞聲科技",
    "0285.HK": "比亞迪電子",
    "1415.HK": "高偉電子",
    "0268.HK": "金蝶國際",
    "3888.HK": "金山軟件",
    "0772.HK": "閱文集團",
    "6618.HK": "京東健康",
    "0241.HK": "阿里健康",
    "1833.HK": "平安好醫生",
    "9898.HK": "微博-SW",
    "1797.HK": "東方甄選",
    "0354.HK": "中國軟件國際",
    "2400.HK": "心動公司",
    "0020.HK": "商湯-W",
    "9660.HK": "地平線機器人-W",
    "2423.HK": "貝殼-W",
    "6690.HK": "海爾智家",
    "0300.HK": "美的集團",
    "0522.HK": "ASMPT",
    "6088.HK": "鴻騰精密",
    "1896.HK": "貓眼娛樂",
    "2013.HK": "微盟集團",
    "9923.HK": "移卡",
    "1698.HK": "騰訊音樂-SW",
    "9899.HK": "網易雲音樂",
    # 金融、銀行及保險
    "0005.HK": "匯豐控股",
    "1299.HK": "友邦保險",
    "0388.HK": "香港交易所",
    "0939.HK": "建設銀行",
    "1398.HK": "工商銀行",
    "3988.HK": "中國銀行",
    "1288.HK": "農業銀行",
    "3968.HK": "招商銀行",
    "3328.HK": "交通銀行",
    "1658.HK": "郵儲銀行",
    "0998.HK": "中信銀行",
    "2388.HK": "中銀香港",
    "2888.HK": "渣打集團",
    "2318.HK": "中國平安",
    "2628.HK": "中國人壽",
    "2601.HK": "中國太保",
    "1339.HK": "中國人民保險集團",
    "2328.HK": "中國財險",
    "1336.HK": "新華保險",
    "0966.HK": "中國太平",
    "6030.HK": "中信証券",
    "3908.HK": "中金公司",
    "6886.HK": "HTSC",
    "1776.HK": "廣發証券",
    "2611.HK": "國泰君安",
    "0267.HK": "中信股份",
    # 新能源汽車與汽車產業鏈
    "1211.HK": "比亞迪股份",
    "2015.HK": "理想汽車-W",
    "9868.HK": "小鵬汽車-W",
    "9866.HK": "蔚來-SW",
    "9863.HK": "零跑汽車",
    "0175.HK": "吉利汽車",
    "2333.HK": "長城汽車",
    "2238.HK": "廣汽集團",
    "3606.HK": "福耀玻璃",
    "0881.HK": "中升控股",
    "1316.HK": "耐世特",
    "0425.HK": "敏實集團",
    "1585.HK": "雅迪控股",
    # 消費、餐飲、零售及旅遊
    "9992.HK": "泡泡瑪特",
    "6181.HK": "老鋪黃金",
    "2020.HK": "安踏體育",
    "2331.HK": "李寧",
    "2313.HK": "申洲國際",
    "3998.HK": "波司登",
    "6110.HK": "滔搏",
    "1876.HK": "百威亞太",
    "0291.HK": "華潤啤酒",
    "0168.HK": "青島啤酒股份",
    "9633.HK": "農夫山泉",
    "2319.HK": "蒙牛乳業",
    "0322.HK": "康師傅控股",
    "0220.HK": "統一企業中國",
    "0151.HK": "中國旺旺",
    "0288.HK": "萬洲國際",
    "6862.HK": "海底撈",
    "9987.HK": "百勝中國",
    "9922.HK": "九毛九",
    "0520.HK": "呷哺呷哺",
    "1929.HK": "周大福",
    "0590.HK": "六福集團",
    "1910.HK": "新秀麗",
    "1913.HK": "普拉達",
    "9896.HK": "名創優品",
    "6969.HK": "思摩爾國際",
    "0027.HK": "銀河娛樂",
    "1928.HK": "金沙中國有限公司",
    "1128.HK": "永利澳門",
    "2282.HK": "美高梅中國",
    "0880.HK": "澳博控股",
    "0293.HK": "國泰航空",
    "0753.HK": "中國國航",
    "1055.HK": "中國南方航空股份",
    "0670.HK": "中國東方航空股份",
    "1880.HK": "中國中免",
    # 醫藥與生物科技
    "2269.HK": "藥明生物",
    "2359.HK": "藥明康德",
    "2268.HK": "藥明合聯",
    "6160.HK": "百濟神州",
    "1801.HK": "信達生物",
    "9926.HK": "康方生物",
    "1177.HK": "中國生物製藥",
    "1093.HK": "石藥集團",
    "3692.HK": "翰森製藥",
    "1099.HK": "國藥控股",
    "2607.HK": "上海醫藥",
    "1548.HK": "金斯瑞生物科技",
    "2196.HK": "復星醫藥",
    "1530.HK": "三生製藥",
    "6855.HK": "亞盛醫藥-B",
    "1952.HK": "雲頂新耀-B",
    "9969.HK": "諾誠健華",
    "6990.HK": "科倫博泰生物-B",
    "1066.HK": "威高股份",
    "0853.HK": "微創醫療",
    "2096.HK": "先聲藥業",
    "0570.HK": "中國中藥",
    # 能源、資源、黃金及原材料
    "0883.HK": "中國海洋石油",
    "0857.HK": "中國石油股份",
    "0386.HK": "中國石油化工股份",
    "1088.HK": "中國神華",
    "1171.HK": "兗礦能源",
    "1898.HK": "中煤能源",
    "2899.HK": "紫金礦業",
    "1818.HK": "招金礦業",
    "1787.HK": "山東黃金",
    "2099.HK": "中國黃金國際",
    "1378.HK": "中國宏橋",
    "2600.HK": "中國鋁業",
    "3993.HK": "洛陽鉬業",
    "0358.HK": "江西銅業股份",
    "1208.HK": "五礦資源",
    "1772.HK": "贛鋒鋰業",
    "9696.HK": "天齊鋰業",
    "0914.HK": "海螺水泥",
    "3323.HK": "中國建材",
    "0968.HK": "信義光能",
    "6865.HK": "福萊特玻璃",
    "3800.HK": "協鑫科技",
    "0868.HK": "信義玻璃",
    # 電訊與公用事業
    "0941.HK": "中國移動",
    "0728.HK": "中國電信",
    "0762.HK": "中國聯通",
    "0788.HK": "中國鐵塔",
    "0002.HK": "中電控股",
    "0003.HK": "香港中華煤氣",
    "0006.HK": "電能實業",
    "1038.HK": "長江基建集團",
    "0836.HK": "華潤電力",
    "0916.HK": "龍源電力",
    "0902.HK": "華能國際電力股份",
    "2380.HK": "中國電力",
    "1816.HK": "中廣核電力",
    "2688.HK": "新奧能源",
    "0384.HK": "中國燃氣",
    "1193.HK": "華潤燃氣",
    "0270.HK": "粵海投資",
    "0371.HK": "北控水務集團",
    "0066.HK": "港鐵公司",
    # 地產、物管、綜合企業及工業航運
    "0001.HK": "長和",
    "1113.HK": "長實集團",
    "0016.HK": "新鴻基地產",
    "0012.HK": "恒基地產",
    "0017.HK": "新世界發展",
    "1997.HK": "九龍倉置業",
    "0004.HK": "九龍倉集團",
    "0823.HK": "領展房產基金",
    "0083.HK": "信和置業",
    "0101.HK": "恒隆地產",
    "1972.HK": "太古地產",
    "0019.HK": "太古股份公司A",
    "0688.HK": "中國海外發展",
    "1109.HK": "華潤置地",
    "0960.HK": "龍湖集團",
    "2202.HK": "萬科企業",
    "0123.HK": "越秀地產",
    "1209.HK": "華潤萬象生活",
    "6098.HK": "碧桂園服務",
    "2669.HK": "中海物業",
    "0669.HK": "創科實業",
    "2338.HK": "濰柴動力",
    "1766.HK": "中國中車",
    "3898.HK": "時代電氣",
    "0390.HK": "中國中鐵",
    "1186.HK": "中國鐵建",
    "1800.HK": "中國交通建設",
    "3311.HK": "中國建築國際",
    "1919.HK": "中遠海控",
    "0316.HK": "東方海外國際",
    "1308.HK": "海豐國際",
    "1138.HK": "中遠海能",
    "2618.HK": "京東物流",
    "2057.HK": "中通快遞-W",
    "6936.HK": "順豐控股",
    "1519.HK": "極兔速遞-W",
    "0144.HK": "招商局港口",
    "1199.HK": "中遠海運港口",
    "0135.HK": "昆侖能源",
    "1044.HK": "恒安國際",
    "2357.HK": "中航科工",
    "2208.HK": "金風科技",
    "0631.HK": "三一國際",
    "1157.HK": "中聯重科",
    # 港股高流動性核心 ETF
    "2800.HK": "盈富基金",
    "2828.HK": "恒生中國企業",
}

# 港交所 Top 30 高流動性股票期權白名單
HK_TOP30_OPTIONS_WHITELIST: set[str] = {
    "0700.HK", "9988.HK", "3690.HK", "1810.HK", "1211.HK",
    "0388.HK", "0941.HK", "0005.HK", "1299.HK", "2318.HK",
    "3988.HK", "0939.HK", "1398.HK", "2628.HK", "0883.HK",
    "0857.HK", "1024.HK", "9618.HK", "9888.HK", "2015.HK",
    "9868.HK", "1816.HK", "0981.HK", "2382.HK", "0027.HK",
    "1928.HK", "0016.HK", "0001.HK", "2800.HK", "2828.HK",
}

# 美股後備名單（僅在 Wikipedia 無法存取時啟用）
US_FALLBACK_STOCKS: Dict[str, Tuple[str, str]] = {
    "AAPL": ("Apple Inc.", "NASDAQ"),
    "MSFT": ("Microsoft Corporation", "NASDAQ"),
    "NVDA": ("NVIDIA Corporation", "NASDAQ"),
    "AMZN": ("Amazon.com, Inc.", "NASDAQ"),
    "GOOGL": ("Alphabet Inc. (Class A)", "NASDAQ"),
    "META": ("Meta Platforms, Inc.", "NASDAQ"),
    "TSLA": ("Tesla, Inc.", "NASDAQ"),
    "AVGO": ("Broadcom Inc.", "NASDAQ"),
    "BRK-B": ("Berkshire Hathaway Inc.", "NYSE"),
    "LLY": ("Eli Lilly and Company", "NYSE"),
    "JPM": ("JPMorgan Chase & Co.", "NYSE"),
    "V": ("Visa Inc.", "NYSE"),
    "WMT": ("Walmart Inc.", "NYSE"),
    "MA": ("Mastercard Incorporated", "NYSE"),
    "UNH": ("UnitedHealth Group Incorporated", "NYSE"),
    "XOM": ("Exxon Mobil Corporation", "NYSE"),
    "ORCL": ("Oracle Corporation", "NYSE"),
    "COST": ("Costco Wholesale Corporation", "NASDAQ"),
    "HD": ("The Home Depot, Inc.", "NYSE"),
    "PG": ("The Procter & Gamble Company", "NYSE"),
    "NFLX": ("Netflix, Inc.", "NASDAQ"),
    "JNJ": ("Johnson & Johnson", "NYSE"),
    "ABBV": ("AbbVie Inc.", "NYSE"),
    "BAC": ("Bank of America Corporation", "NYSE"),
    "CRM": ("Salesforce, Inc.", "NYSE"),
    "AMD": ("Advanced Micro Devices, Inc.", "NASDAQ"),
    "PEP": ("PepsiCo, Inc.", "NASDAQ"),
    "KO": ("The Coca-Cola Company", "NYSE"),
    "TMO": ("Thermo Fisher Scientific Inc.", "NYSE"),
    "CSCO": ("Cisco Systems, Inc.", "NASDAQ"),
    "ADBE": ("Adobe Inc.", "NASDAQ"),
    "LIN": ("Linde plc", "NASDAQ"),
    "WFC": ("Wells Fargo & Company", "NYSE"),
    "ACN": ("Accenture plc", "NYSE"),
    "MCD": ("McDonald's Corporation", "NYSE"),
    "DIS": ("The Walt Disney Company", "NYSE"),
    "ABT": ("Abbott Laboratories", "NYSE"),
    "QCOM": ("QUALCOMM Incorporated", "NASDAQ"),
    "INTU": ("Intuit Inc.", "NASDAQ"),
    "TXN": ("Texas Instruments Incorporated", "NASDAQ"),
    "NOW": ("ServiceNow, Inc.", "NYSE"),
    "GE": ("GE Aerospace", "NYSE"),
    "ISRG": ("Intuitive Surgical, Inc.", "NASDAQ"),
    "AMAT": ("Applied Materials, Inc.", "NASDAQ"),
    "CAT": ("Caterpillar Inc.", "NYSE"),
    "GS": ("The Goldman Sachs Group, Inc.", "NYSE"),
    "BKNG": ("Booking Holdings Inc.", "NASDAQ"),
    "PM": ("Philip Morris International Inc.", "NYSE"),
    "UBER": ("Uber Technologies, Inc.", "NYSE"),
    "SPGI": ("S&P Global Inc.", "NYSE"),
    "MS": ("Morgan Stanley", "NYSE"),
    "PFE": ("Pfizer Inc.", "NYSE"),
    "BLK": ("BlackRock, Inc.", "NYSE"),
    "HON": ("Honeywell International Inc.", "NASDAQ"),
    "LOW": ("Lowe's Companies, Inc.", "NYSE"),
    "CMCSA": ("Comcast Corporation", "NASDAQ"),
    "NEE": ("NextEra Energy, Inc.", "NYSE"),
    "UNP": ("Union Pacific Corporation", "NYSE"),
    "PANW": ("Palo Alto Networks, Inc.", "NASDAQ"),
    "CRWD": ("CrowdStrike Holdings, Inc.", "NASDAQ"),
    "PLTR": ("Palantir Technologies Inc.", "NASDAQ"),
    "APP": ("AppLovin Corporation", "NASDAQ"),
    "MSTR": ("Strategy Inc.", "NASDAQ"),
    "AXON": ("Axon Enterprise, Inc.", "NASDAQ"),
    "MELI": ("MercadoLibre, Inc.", "NASDAQ"),
    "KLAC": ("KLA Corporation", "NASDAQ"),
    "LRCX": ("Lam Research Corporation", "NASDAQ"),
    "ASML": ("ASML Holding N.V.", "NASDAQ"),
    "MU": ("Micron Technology, Inc.", "NASDAQ"),
    "SNPS": ("Synopsys, Inc.", "NASDAQ"),
    "CDNS": ("Cadence Design Systems, Inc.", "NASDAQ"),
    "MRVL": ("Marvell Technology, Inc.", "NASDAQ"),
    "FTNT": ("Fortinet, Inc.", "NASDAQ"),
    "ANET": ("Arista Networks, Inc.", "NYSE"),
    "CMG": ("Chipotle Mexican Grill, Inc.", "NYSE"),
    "SBUX": ("Starbucks Corporation", "NASDAQ"),
    "NKE": ("NIKE, Inc.", "NYSE"),
    "BA": ("The Boeing Company", "NYSE"),
    "LMT": ("Lockheed Martin Corporation", "NYSE"),
    "RTX": ("RTX Corporation", "NYSE"),
    "CVX": ("Chevron Corporation", "NYSE"),
    "COP": ("ConocoPhillips", "NYSE"),
    "C": ("Citigroup Inc.", "NYSE"),
    "SCHW": ("The Charles Schwab Corporation", "NYSE"),
    "PYPL": ("PayPal Holdings, Inc.", "NASDAQ"),
    "INTC": ("Intel Corporation", "NASDAQ"),
    "ARM": ("Arm Holdings plc", "NASDAQ"),
    "CEG": ("Constellation Energy Corporation", "NASDAQ"),
    "VST": ("Vistra Corp.", "NYSE"),
    "GEV": ("GE Vernova Inc.", "NYSE"),
    "SPOT": ("Spotify Technology S.A.", "NYSE"),
    "SHOP": ("Shopify Inc.", "NASDAQ"),
    "COIN": ("Coinbase Global, Inc.", "NASDAQ"),
    "HOOD": ("Robinhood Markets, Inc.", "NASDAQ"),
    "DASH": ("DoorDash, Inc.", "NASDAQ"),
    "ABNB": ("Airbnb, Inc.", "NASDAQ"),
    "TTD": ("The Trade Desk, Inc.", "NASDAQ"),
    "DDOG": ("Datadog, Inc.", "NASDAQ"),
    "ZS": ("Zscaler, Inc.", "NASDAQ"),
    "TEAM": ("Atlassian Corporation", "NASDAQ"),
}

EXCHANGE_TO_TV: Dict[str, str] = {
    "NMS": "NASDAQ",
    "NGM": "NASDAQ",
    "NCM": "NASDAQ",
    "NAS": "NASDAQ",
    "NASDAQ": "NASDAQ",
    "NYQ": "NYSE",
    "NYSE": "NYSE",
    "ASE": "AMEX",
    "AMEX": "AMEX",
    "PCX": "NYSEARCA",
    "BTS": "CBOE",
    "HKG": "HKEX",
    "SEHK": "HKEX",
    "HKEX": "HKEX",
}


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
@dataclass
class UnusualCallContract:
    expiry: str
    strike: float
    last_price: float
    volume: int
    open_interest: int
    vol_oi_ratio: float
    est_notional: float
    dte: int
    bid: Optional[float] = None
    ask: Optional[float] = None
    spread_pct: Optional[float] = None
    liquidity: str = "UNKNOWN"
    side_bias: str = "NEUTRAL"
    side_bias_zh: str = "中性成交"
    iv_pct: Optional[float] = None
    iv_hv_ratio: Optional[float] = None
    iv_verdict_zh: Optional[str] = None
    crosses_earnings: bool = False
    earnings_warning: Optional[str] = None


@dataclass
class SwingCallSuggestion:
    expiry: str
    strike: float
    last_price: float
    iv_pct: Optional[float]
    dte: int
    bid: Optional[float] = None
    ask: Optional[float] = None
    spread_pct: Optional[float] = None
    liquidity: str = "UNKNOWN"
    iv_hv_ratio: Optional[float] = None
    iv_verdict_zh: Optional[str] = None
    strategy_hint: Optional[str] = None
    crosses_earnings: bool = False
    earnings_warning: Optional[str] = None


DEFAULT_HK_EXTRA_UNIVERSE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "docs",
    "data",
    "hk_extra_universe.json",
)
HK_LIQUIDITY_HIGH_HKD = 50_000_000.0
HK_LIQUIDITY_MEDIUM_HKD = 10_000_000.0
HK_SMALLCAP_DEFAULT_MIN_TURNOVER_HKD = 2_000_000.0
HK_EXTRA_MAX_STALE_TRADING_DAYS = 3
HK_FIXED_HOLIDAYS_MD: Set[Tuple[int, int]] = {(1, 1), (12, 25), (12, 26)}
HK_SETTLEMENT_WARN_DAYS = 5
HK_MAX_STOP_LOSS_PCT = 50.0
HK_BEAR_MIN_VOL_RATIO = 1.3
HK_BEAR_MIN_AVG_TURNOVER_HKD = 20_000_000.0

_HK_VALID_CORP_ACTION_STATUSES = {
    "NORMAL",
    "DRIED_UP_LAUNCH",
    "HIGH_RISK_ONGOING",
    "FREQUENT_DILUTION",
    "EXCLUDE_SERIAL_DILUTER",
}
_HK_DILUTION_RISK_STATUSES = {
    "HIGH_RISK_ONGOING",
    "FREQUENT_DILUTION",
    "EXCLUDE_SERIAL_DILUTER",
}
_HK_VALID_SDI_STATUSES = {
    "NONE",
    "INSIDER_BUYING",
    "INSIDER_SELLING",
}

_HK_EXTRA_SUSPENSION_KEYS: Tuple[str, ...] = (
    "suspended",
    "isSuspended",
    "is_suspended",
    "halted",
    "isHalted",
    "is_halted",
    "delisted",
    "isDelisted",
    "is_delisted",
)
_HK_EXTRA_RISK_KEYWORDS_ZH: Tuple[str, ...] = ("供股", "合股", "攤薄", "清盤", "除牌", "停牌")
_HK_EXTRA_RISK_KEYWORDS_EN: Tuple[str, ...] = (
    "suspended",
    "suspend",
    "halted",
    "delisted",
    "delist",
    "winding up",
    "liquidation",
    "rights issue",
    "consolidation",
)


@dataclass
class HKBearCandidate:
    ticker: str
    display_code: str
    name: str
    close: float
    pct_change: float
    vol_ratio: float
    close_pos: float
    avg_turnover_20d_m: float
    atr14: Optional[float]
    stop_loss: Optional[float]
    tv_url: str
    trade_date: str


@dataclass
class HKOptionGuidance:
    in_whitelist: bool
    strike_low: Optional[float] = None
    strike_high: Optional[float] = None
    expiry_label: Optional[str] = None
    dte: Optional[int] = None
    settlement_warning: Optional[str] = None


@dataclass
class StockCandidate:
    ticker: str
    display_code: str
    name: str
    close: float
    pct_change: float
    vol_ratio: float
    tv_url: str
    trade_date: str
    unusual_call: Optional[UnusualCallContract] = None
    swing_call: Optional[SwingCallSuggestion] = None
    hk_option_guide: Optional[HKOptionGuidance] = None
    close_pos: float = 1.0
    ema50_ext_pct: float = 0.0
    is_overextended: bool = False
    atr14: Optional[float] = None
    stop_loss: Optional[float] = None
    hv20_pct: Optional[float] = None
    rs_63d_pct: Optional[float] = None
    earnings_date: Optional[str] = None
    days_to_earnings: Optional[int] = None
    avg_turnover_20d: Optional[float] = None
    turnover_today: Optional[float] = None
    liquidity_tier: Optional[str] = None
    liquidity_label_zh: Optional[str] = None
    passes_liquidity: bool = True
    from_extra_pool: bool = False
    base_score: Optional[int] = None
    chip_corp_score_delta: int = 0
    composite_score: Optional[int] = None
    ccass_top5_pct: Optional[float] = None
    ccass_top10_pct: Optional[float] = None
    ccass_top5_delta_5d: Optional[float] = None
    corp_action_status: Optional[str] = None
    corp_action_summary: Optional[str] = None
    sdi_status: Optional[str] = None
    sdi_summary: Optional[str] = None
    chip_corp_tags: List[Dict[str, object]] = field(default_factory=list)


@dataclass
class UnusualCallRadarItem:
    ticker: str
    display_code: str
    name: str
    close: float
    pct_change: float
    vol_ratio: float
    contract: UnusualCallContract
    tv_url: str


# ---------------------------------------------------------------------------
# Universe Fetchers
# ---------------------------------------------------------------------------
def _http_get_with_retry(url: str, max_retries: int = 3, timeout: int = 20) -> Optional[str]:
    """帶重試機制的 HTTP GET。"""
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout)
            resp.raise_for_status()
            return resp.text
        except Exception as exc:
            logger.warning("抓取 %s 失敗 (第 %d/%d 次): %s", url, attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(1.5 * attempt)
    return None


def get_us_universe() -> Dict[str, Tuple[str, str]]:
    """
    從 Wikipedia 動態取得 S&P 500 及 Nasdaq 100 成份股。
    回傳：{yf_ticker: (company_name, exchange_hint)}
    """
    universe: Dict[str, Tuple[str, str]] = {}

    # 1. S&P 500
    sp500_html = _http_get_with_retry("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    if sp500_html:
        try:
            soup = BeautifulSoup(sp500_html, "html.parser")
            table = soup.find("table", {"id": "constituents"}) or soup.find("table", {"class": "wikitable"})
            if table:
                for row in table.find_all("tr")[1:]:
                    cols = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
                    if len(cols) >= 2 and cols[0]:
                        raw_sym = cols[0].strip().upper()
                        yf_sym = raw_sym.replace(".", "-")
                        name = cols[1].strip() or raw_sym
                        universe[yf_sym] = (name, "")
            logger.info("已從 Wikipedia 載入 S&P 500 成份股：%d 隻", len(universe))
        except Exception as exc:
            logger.warning("解析 S&P 500 表格失敗：%s", exc)

    # 2. Nasdaq 100（嘗試獨立成份股頁面，若失敗則退回主頁）
    ndx_urls = [
        "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies",
        "https://en.wikipedia.org/wiki/Nasdaq-100",
    ]
    ndx_count = 0
    for ndx_url in ndx_urls:
        ndx_html = _http_get_with_retry(ndx_url)
        if not ndx_html:
            continue
        try:
            soup = BeautifulSoup(ndx_html, "html.parser")
            for table in soup.find_all("table", {"class": "wikitable"}):
                header_row = table.find("tr")
                if not header_row:
                    continue
                headers = [th.get_text(strip=True).lower() for th in header_row.find_all(["th", "td"])]
                ticker_idx = next(
                    (i for i, h in enumerate(headers) if "ticker" in h or "symbol" in h),
                    None,
                )
                company_idx = next(
                    (i for i, h in enumerate(headers) if "company" in h or "security" in h),
                    None,
                )
                if ticker_idx is not None and company_idx is not None:
                    for row in table.find_all("tr")[1:]:
                        cols = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
                        if len(cols) > max(ticker_idx, company_idx):
                            raw_sym = cols[ticker_idx].strip().upper()
                            if not raw_sym or not re.match(r"^[A-Z0-9.\-]+$", raw_sym):
                                continue
                            yf_sym = raw_sym.replace(".", "-")
                            name = cols[company_idx].strip() or raw_sym
                            universe[yf_sym] = (name, "NASDAQ")
                            ndx_count += 1
                    if ndx_count > 0:
                        break
            if ndx_count > 0:
                logger.info("已從 Wikipedia 載入 Nasdaq 100 成份股：%d 隻", ndx_count)
                break
        except Exception as exc:
            logger.warning("解析 Nasdaq 100 表格失敗 (%s)：%s", ndx_url, exc)

    if len(universe) < 50:
        logger.warning("線上成份股名單不足，切換至內置主要美股清單。")
        universe.update(US_FALLBACK_STOCKS)

    logger.info("美股掃描股票池總數：%d 隻", len(universe))
    return universe


def _clean_hk_text(val: object) -> str:
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, float) and not math.isfinite(val):
        return ""
    text = str(val).strip()
    if text.lower() in {"", "nan", "none", "null", "inf", "-inf", "infinity", "-infinity"}:
        return ""
    return text


def _is_hk_extra_risk_entry(entry: object) -> bool:
    """防衛性檢查港股副池單筆條目是否含停牌/除牌/供股/合股等風險標記。"""
    if isinstance(entry, dict):
        for k in _HK_EXTRA_SUSPENSION_KEYS:
            v = entry.get(k)
            if isinstance(v, bool) and v:
                return True
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v != 0:
                return True
            if isinstance(v, str) and v.strip().lower() in {"1", "true", "yes", "y", "suspended", "halted", "delisted", "停牌", "除牌"}:
                return True
        text_parts = []
        for k in ("name", "company", "status", "tradingStatus", "trading_status", "warning", "warnings", "risk", "risks", "riskFlags", "flags", "notes", "note"):
            v = entry.get(k)
            if v is not None:
                text_parts.append(str(v))
        combined = " ".join(text_parts)
    elif isinstance(entry, str):
        combined = entry
    else:
        return False

    if not combined:
        return False
    if any(kw in combined for kw in _HK_EXTRA_RISK_KEYWORDS_ZH):
        return True
    low = combined.lower()
    if any(kw in low for kw in _HK_EXTRA_RISK_KEYWORDS_EN):
        return True
    return False


def _normalize_hk_ticker(raw: object) -> Optional[str]:
    """將各類港股代碼格式（如 700、0700.HK、HKEX:00700、SEHK:0700、HKG:9988.HKG）標準化為 Yahoo Finance 格式（0700.HK）。"""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return None
        text = str(int(raw))
    else:
        text = str(raw).strip().upper()
    if not text:
        return None
    match = re.fullmatch(r"(?:(?:HKEX|SEHK|HKG)\s*:\s*)?0*(\d{1,5})(?:\.HKG?)?", text)
    if not match:
        return None
    num = int(match.group(1))
    if num <= 0:
        return None
    return f"{num:04d}.HK"


def _parse_hk_code_digits(raw: object) -> Optional[str]:
    """解析港股代號為去前導零之純數字字串（如 SEHK:00700 -> '700'），供 TradingView / HKEX 連結共用。"""
    norm = _normalize_hk_ticker(raw)
    if not norm:
        return None
    digits = norm[:-3].lstrip("0")
    return digits or None


def build_hkex_quote_url(ticker: object) -> str:
    """建立安全編碼之港交所即時報價頁面 URL。"""
    digits = _parse_hk_code_digits(ticker)
    if not digits:
        return ""
    return f"https://www.hkex.com.hk/Market-Data/Securities-Prices/Equities/Equities-Quote?sym={quote(digits, safe='')}&sc_lang=zh-HK"


def build_hkex_news_url(ticker: object) -> str:
    """建立安全編碼之 HKEXnews 披露易公司公告查詢 URL（5 位數代號）。"""
    digits = _parse_hk_code_digits(ticker)
    if not digits:
        return ""
    code5 = digits.zfill(5)
    return f"https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh&stockCode={quote(code5, safe='')}"


def _parse_optional_bounded_float(
    val: object,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
    ndigits: int = 2,
) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    num: Optional[float] = None
    if isinstance(val, (int, float)):
        num = float(val)
    elif isinstance(val, str):
        s = val.strip().rstrip("%").strip()
        if not s:
            return None
        try:
            num = float(s)
        except ValueError:
            return None
    if num is None or not math.isfinite(num):
        return None
    if min_val is not None and num < min_val:
        return None
    if max_val is not None and num > max_val:
        return None
    return round(num, ndigits)


def _normalize_hk_corp_action_status(val: object) -> Optional[str]:
    text = _clean_hk_text(val).upper()
    if not text:
        return None
    if text in _HK_VALID_CORP_ACTION_STATUSES:
        return text
    if "DRIED" in text or "DRY" in text:
        return "DRIED_UP_LAUNCH"
    if "SERIAL" in text or "DILUTER" in text:
        return "EXCLUDE_SERIAL_DILUTER"
    if "FREQUENT" in text or "DILUT" in text:
        return "FREQUENT_DILUTION"
    if "ONGOING" in text or "HIGH_RISK" in text:
        return "HIGH_RISK_ONGOING"
    if text in {"CLEAN", "OK"}:
        return "NORMAL"
    return None


def _normalize_hk_sdi_status(val: object) -> Optional[str]:
    if isinstance(val, str) and val.strip().upper() == "NONE":
        return "NONE"
    text = _clean_hk_text(val).upper()
    if not text:
        return None
    if text in _HK_VALID_SDI_STATUSES:
        return text
    if "BUY" in text or "INCREASE" in text or "增持" in text:
        return "INSIDER_BUYING"
    if "SELL" in text or "REDUCE" in text or "減持" in text:
        return "INSIDER_SELLING"
    if text in {"NEUTRAL", "NO_CHANGE"}:
        return "NONE"
    return None


def _extract_hk_extra_stock_metadata(raw_val: object) -> Dict[str, object]:
    """安全提取副池單股的 CCASS / 披露易財技 / SDI 欄位，缺值一律 fallback 為 None，絕不造假。"""
    if not isinstance(raw_val, dict):
        return {
            "name": _clean_hk_text(raw_val),
            "ccassTop5Pct": None,
            "ccassTop10Pct": None,
            "ccassTop5Delta5d": None,
            "corpActionStatus": None,
            "corpActionSummary": None,
            "sdiStatus": None,
            "sdiSummary": None,
            "turnoverM": None,
            "radarPriorityScore": None,
            "radarTags": [],
        }

    top5 = None
    for k in ("ccassTop5Pct", "ccass_top5_pct", "top5_pct", "top5Pct"):
        if k in raw_val:
            top5 = _parse_optional_bounded_float(raw_val.get(k), 0.0, 100.0, 2)
            if top5 is not None:
                break

    top10 = None
    for k in ("ccassTop10Pct", "ccass_top10_pct", "top10_pct", "top10Pct"):
        if k in raw_val:
            top10 = _parse_optional_bounded_float(raw_val.get(k), 0.0, 100.0, 2)
            if top10 is not None:
                break

    delta5d = None
    for k in ("ccassTop5Delta5d", "ccass_top5_delta_5d", "top5_delta_5d", "top5Delta5d"):
        if k in raw_val:
            delta5d = _parse_optional_bounded_float(raw_val.get(k), -100.0, 100.0, 2)
            if delta5d is not None:
                break

    corp_status = None
    for k in ("corpActionStatus", "corp_action_status"):
        if k in raw_val:
            corp_status = _normalize_hk_corp_action_status(raw_val.get(k))
            if corp_status is not None:
                break

    corp_summary = None
    for k in ("corpActionSummary", "corp_action_summary"):
        if k in raw_val:
            cleaned = _clean_hk_text(raw_val.get(k))
            if cleaned:
                corp_summary = cleaned
                break

    sdi_status = None
    for k in ("sdiStatus", "sdi_status"):
        if k in raw_val:
            sdi_status = _normalize_hk_sdi_status(raw_val.get(k))
            if sdi_status is not None:
                break

    sdi_summary = None
    for k in ("sdiSummary", "sdi_summary"):
        if k in raw_val:
            cleaned = _clean_hk_text(raw_val.get(k))
            if cleaned:
                sdi_summary = cleaned
                break

    turnover_m = None
    for k in ("turnoverM", "turnover_m", "avgTurnover20dM"):
        if k in raw_val:
            turnover_m = _parse_optional_bounded_float(raw_val.get(k), 0.0, None, 2)
            if turnover_m is not None:
                break

    prio = None
    for k in ("radarPriorityScore", "priority_score", "priorityScore"):
        if k in raw_val:
            prio = _parse_optional_bounded_float(raw_val.get(k), 0.0, 100.0, 1)
            if prio is not None:
                break

    raw_tags = raw_val.get("radarTags") if "radarTags" in raw_val else raw_val.get("tags")
    clean_tags: List[str] = []
    if isinstance(raw_tags, (list, tuple)):
        for t in raw_tags:
            ct = _clean_hk_text(t)
            if ct and ct not in clean_tags:
                clean_tags.append(ct)

    return {
        "name": _clean_hk_text(raw_val.get("name")) or _clean_hk_text(raw_val.get("company")),
        "ccassTop5Pct": top5,
        "ccassTop10Pct": top10,
        "ccassTop5Delta5d": delta5d,
        "corpActionStatus": corp_status,
        "corpActionSummary": corp_summary,
        "sdiStatus": sdi_status,
        "sdiSummary": sdi_summary,
        "turnoverM": turnover_m,
        "radarPriorityScore": prio,
        "radarTags": clean_tags,
    }


def _load_local_hk_extra_metadata(extra_universe_path: Optional[str] = None) -> Dict[str, Dict[str, object]]:
    """讀取港股本地副池完整中繼資料（含 CCASS / 披露易財技 / SDI），缺值安全 fallback 為 None。"""
    resolved_path = (
        extra_universe_path
        if extra_universe_path is not None
        else (os.environ.get("HK_EXTRA_UNIVERSE_PATH", "").strip() or DEFAULT_HK_EXTRA_UNIVERSE_PATH)
    )
    if not resolved_path or not os.path.isfile(resolved_path):
        return {}

    try:
        with open(resolved_path, "r", encoding="utf-8") as f:
            raw_data = json.load(f)
    except Exception as exc:
        logger.warning("讀取本地港股補充清單失敗 (%s)：%s", resolved_path, exc)
        return {}

    if isinstance(raw_data, dict):
        for wrapper_key in ("stocks", "tickers", "items", "universe", "candidates", "records", "data"):
            if wrapper_key in raw_data and isinstance(raw_data[wrapper_key], (dict, list)):
                raw_data = raw_data[wrapper_key]
                break
        if isinstance(raw_data, dict):
            for nested_key in ("stocks", "tickers", "items", "candidates", "records"):
                if nested_key in raw_data and isinstance(raw_data[nested_key], (dict, list)):
                    raw_data = raw_data[nested_key]
                    break

    meta_map: Dict[str, Dict[str, object]] = {}
    if isinstance(raw_data, dict):
        for raw_key, raw_val in raw_data.items():
            if isinstance(raw_key, str) and raw_key.startswith("_"):
                continue
            norm = _normalize_hk_ticker(raw_key)
            if not norm:
                continue
            if _is_hk_extra_risk_entry(raw_val):
                continue
            extracted = _extract_hk_extra_stock_metadata(raw_val)
            if norm not in meta_map:
                meta_map[norm] = extracted
            elif not meta_map[norm].get("name") and extracted.get("name"):
                meta_map[norm]["name"] = extracted["name"]
    elif isinstance(raw_data, list):
        for item in raw_data:
            if isinstance(item, str):
                norm = _normalize_hk_ticker(item)
                if norm and norm not in meta_map:
                    meta_map[norm] = _extract_hk_extra_stock_metadata("")
            elif isinstance(item, dict):
                if _is_hk_extra_risk_entry(item):
                    continue
                raw_code = (
                    item.get("ticker")
                    or item.get("symbol")
                    or item.get("code")
                    or item.get("stock_code")
                    or item.get("stockCode")
                    or item.get("displayCode")
                )
                norm = _normalize_hk_ticker(raw_code)
                if not norm:
                    continue
                extracted = _extract_hk_extra_stock_metadata(item)
                if norm not in meta_map:
                    meta_map[norm] = extracted
                elif not meta_map[norm].get("name") and extracted.get("name"):
                    meta_map[norm]["name"] = extracted["name"]

    return meta_map


def _load_local_hk_extra_universe(extra_universe_path: Optional[str] = None) -> Dict[str, str]:
    """
    讀取可選的港股本地補充清單 JSON（預設 docs/data/hk_extra_universe.json），回傳 {ticker: name}。
    """
    meta_map = _load_local_hk_extra_metadata(extra_universe_path)
    return {sym: str(info.get("name") or "") for sym, info in meta_map.items()}


def _count_hk_trading_days_between(
    start_date: date,
    end_date: date,
    trading_dates: Optional[Iterable[date]] = None,
) -> int:
    """計算嚴格大於 start_date 且 <= end_date 的港股交易日數。"""
    if end_date <= start_date:
        return 0
    if trading_dates:
        valid_dates = sorted({d for d in trading_dates if isinstance(d, date)})
        if valid_dates and valid_dates[0] <= start_date and valid_dates[-1] >= end_date:
            return sum(1 for d in valid_dates if start_date < d <= end_date)
    count = 0
    cur = start_date + timedelta(days=1)
    while cur <= end_date:
        if cur.weekday() < 5 and (cur.month, cur.day) not in HK_FIXED_HOLIDAYS_MD:
            count += 1
        cur += timedelta(days=1)
    return count


def evaluate_hk_extra_universe_freshness(
    extra_universe_path: Optional[str] = None,
    latest_trade_date: Optional[object] = None,
    trading_dates: Optional[Iterable[date]] = None,
    max_stale_trading_days: int = HK_EXTRA_MAX_STALE_TRADING_DAYS,
) -> Dict[str, object]:
    """檢查港股副池 hk_extra_universe.json 是否距離最新港股交易日超過 3 個交易日未更新。"""
    resolved_path = (
        extra_universe_path
        if extra_universe_path is not None
        else (os.environ.get("HK_EXTRA_UNIVERSE_PATH", "").strip() or DEFAULT_HK_EXTRA_UNIVERSE_PATH)
    )
    latest_dt = parse_iso_date(str(latest_trade_date)) if latest_trade_date is not None else None
    if latest_dt is None and isinstance(latest_trade_date, date):
        latest_dt = latest_trade_date.date() if isinstance(latest_trade_date, datetime) else latest_trade_date
    latest_iso = latest_dt.strftime("%Y-%m-%d") if latest_dt else None
    max_days = max(1, int(max_stale_trading_days))

    if not resolved_path or not os.path.isfile(resolved_path):
        return {
            "available": False,
            "status": "MISSING",
            "isStale": True,
            "sourceFile": None,
            "sourceScanDate": None,
            "sourceUpdatedAt": None,
            "syncedAtHKT": None,
            "dateSource": None,
            "latestTradeDate": latest_iso,
            "tradingDaysLag": None,
            "maxStaleTradingDays": max_days,
            "stockCount": 0,
            "warningZh": "找不到港股副池檔 hk_extra_universe.json（不影響主池掃描與渲染）。",
        }

    try:
        with open(resolved_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raise ValueError("top-level JSON must be object")
    except Exception:
        return {
            "available": False,
            "status": "INVALID",
            "isStale": True,
            "sourceFile": None,
            "sourceScanDate": None,
            "sourceUpdatedAt": None,
            "syncedAtHKT": None,
            "dateSource": None,
            "latestTradeDate": latest_iso,
            "tradingDaysLag": None,
            "maxStaleTradingDays": max_days,
            "stockCount": 0,
            "warningZh": "港股副池檔 hk_extra_universe.json 格式異常，已跳過載入（不影響主池掃描）。",
        }

    sync_meta = raw.get("_syncMeta") if isinstance(raw.get("_syncMeta"), dict) else {}
    stocks_obj = raw.get("stocks") if isinstance(raw.get("stocks"), (dict, list)) else {}
    stock_count = len(stocks_obj) if isinstance(stocks_obj, (dict, list)) else 0

    source_file = _clean_hk_text(sync_meta.get("sourceFile")) or None
    source_updated_at = _clean_hk_text(sync_meta.get("sourceUpdatedAt") or raw.get("updated_at")) or None
    synced_at_hkt = _clean_hk_text(sync_meta.get("syncedAtHKT")) or None

    extra_dt: Optional[date] = None
    date_source: Optional[str] = None
    for candidate_val, label in (
        (sync_meta.get("sourceScanDate"), "sourceScanDate"),
        (raw.get("scan_date"), "scan_date"),
        (source_updated_at, "sourceUpdatedAt"),
        (synced_at_hkt, "syncedAtHKT"),
    ):
        if candidate_val:
            parsed = parse_iso_date(str(candidate_val))
            if parsed is not None:
                extra_dt = parsed
                date_source = label
                break

    if extra_dt is None:
        try:
            mtime_dt = datetime.fromtimestamp(os.path.getmtime(resolved_path), tz=HKT).date()
            extra_dt = mtime_dt
            date_source = "file_mtime"
        except OSError:
            extra_dt = None

    extra_iso = extra_dt.strftime("%Y-%m-%d") if extra_dt else None
    lag: Optional[int] = None
    if extra_dt is not None and latest_dt is not None:
        lag = _count_hk_trading_days_between(extra_dt, latest_dt, trading_dates=trading_dates)

    is_stale = (lag is not None and lag > max_days) or (extra_dt is None)
    status = "STALE" if is_stale else "OK"
    warning_zh: Optional[str] = None
    if is_stale:
        if lag is not None and extra_iso and latest_iso:
            warning_zh = (
                f"港股細價副池 hk_extra_universe.json 最後更新日期為 {extra_iso}，"
                f"距離最新港股交易日 {latest_iso} 已滯後 {lag} 個交易日（超過 {max_days} 日上限），"
                f"請同步上游 HKSmallCapRadar latest.json（不影響主池正常渲染）。"
            )
        else:
            warning_zh = (
                f"港股細價副池 hk_extra_universe.json 缺少有效同步日期，請重新同步上游 HKSmallCapRadar latest.json。"
            )

    return {
        "available": True,
        "status": status,
        "isStale": is_stale,
        "sourceFile": source_file,
        "sourceScanDate": extra_iso,
        "sourceUpdatedAt": source_updated_at,
        "syncedAtHKT": synced_at_hkt,
        "dateSource": date_source,
        "latestTradeDate": latest_iso,
        "tradingDaysLag": lag,
        "maxStaleTradingDays": max_days,
        "stockCount": stock_count,
        "warningZh": warning_zh,
    }


def compute_hk_five_dim_base_score(
    vol_ratio: object,
    close_pos: object = 0.8,
    rs_63d_pct: object = None,
    is_overextended: bool = False,
) -> int:
    """依五維量價共振原生指標計算 0–100 基礎評分，保留原有五維共振兼容。"""
    score = 60.0
    if isinstance(vol_ratio, (int, float)) and not isinstance(vol_ratio, bool) and math.isfinite(vol_ratio):
        vr = max(1.0, float(vol_ratio))
        score += min(15.0, max(0.0, (vr - 1.5) * 7.5 + 5.0))
    if isinstance(close_pos, (int, float)) and not isinstance(close_pos, bool) and math.isfinite(close_pos):
        cp = max(0.0, min(1.0, float(close_pos)))
        score += max(0.0, (cp - 0.60) * 25.0)
    if isinstance(rs_63d_pct, (int, float)) and not isinstance(rs_63d_pct, bool) and math.isfinite(rs_63d_pct):
        rs = float(rs_63d_pct)
        score += max(-5.0, min(15.0, rs * 0.5))
    if is_overextended:
        score -= 5.0
    return int(max(0, min(100, round(score))))


def evaluate_hk_chip_and_corp_signals(
    extra_meta: Optional[Dict[str, object]],
    base_score: Optional[int] = None,
) -> Dict[str, object]:
    """
    解讀副池 CCASS 集中度、披露易財技狀態（乾涸期 vs 頻密攤薄）與 SDI 內部人增持欄位，
    產生透明加減分與標籤；缺值時安全 fallback 為 None / 0，絕不造假。
    """
    src = extra_meta if isinstance(extra_meta, dict) else {}
    top5 = _parse_optional_bounded_float(src.get("ccassTop5Pct"), 0.0, 100.0, 2)
    top10 = _parse_optional_bounded_float(src.get("ccassTop10Pct"), 0.0, 100.0, 2)
    delta5d = _parse_optional_bounded_float(src.get("ccassTop5Delta5d"), -100.0, 100.0, 2)
    corp_status = _normalize_hk_corp_action_status(src.get("corpActionStatus"))
    corp_summary = _clean_hk_text(src.get("corpActionSummary")) or None
    sdi_status = _normalize_hk_sdi_status(src.get("sdiStatus"))
    sdi_summary = _clean_hk_text(src.get("sdiSummary")) or None

    delta = 0
    tags: List[Dict[str, object]] = []

    if top5 is not None:
        if top5 >= 70.0:
            delta += 6
            tags.append({"key": "ccass_locked", "label": f"🔒 籌碼鎖定 (Top5 {top5:.1f}%)", "tone": "bull", "delta": 6})
        elif top5 >= 55.0:
            delta += 3
            tags.append({"key": "ccass_concentrated", "label": f"📦 籌碼偏集中 (Top5 {top5:.1f}%)", "tone": "cyan", "delta": 3})

    if delta5d is not None:
        if delta5d >= 1.5:
            delta += 4
            tags.append({"key": "ccass_accum", "label": f"📈 5日籌碼增倉 (+{delta5d:.2f}%)", "tone": "bull", "delta": 4})
        elif delta5d <= -2.0:
            delta -= 4
            tags.append({"key": "ccass_distrib", "label": f"📉 5日籌碼派發 ({delta5d:.2f}%)", "tone": "warn", "delta": -4})

    if corp_status == "DRIED_UP_LAUNCH":
        delta += 8
        tags.append({"key": "corp_dried_up", "label": "⭐ 籌碼鎖定／乾涸期", "tone": "bull", "delta": 8})
    elif corp_status in _HK_DILUTION_RISK_STATUSES:
        delta -= 15
        tags.append({"key": "corp_dilution_risk", "label": "🚨 財技攤薄風險", "tone": "danger", "delta": -15})

    if sdi_status == "INSIDER_BUYING":
        delta += 7
        tags.append({"key": "sdi_buying", "label": "💰 SDI 內部人增持", "tone": "bull", "delta": 7})
    elif sdi_status == "INSIDER_SELLING":
        delta -= 8
        tags.append({"key": "sdi_selling", "label": "⚠️ SDI 內部人減持", "tone": "danger", "delta": -8})

    composite: Optional[int] = None
    if base_score is not None and isinstance(base_score, (int, float)) and not isinstance(base_score, bool) and math.isfinite(base_score):
        composite = int(max(0, min(100, round(float(base_score) + delta))))

    return {
        "ccassTop5Pct": top5,
        "ccassTop10Pct": top10,
        "ccassTop5Delta5d": delta5d,
        "corpActionStatus": corp_status,
        "corpActionSummary": corp_summary,
        "sdiStatus": sdi_status,
        "sdiSummary": sdi_summary,
        "chipCorpScoreDelta": delta,
        "compositeScore": composite,
        "chipCorpTags": tags,
    }


def passes_hk_smallcap_liquidity_filter(
    avg_turnover_20d: Optional[float],
    turnover_today: Optional[float],
    is_smallcap: bool,
    min_turnover_hkd: Optional[float] = HK_SMALLCAP_DEFAULT_MIN_TURNOVER_HKD,
) -> Tuple[bool, Optional[str]]:
    """
    港股細價股最小成交額過濾（避免無流動性尾市／競價假量突破混入高優先榜）。
    - 非細價股或門檻 <= 0 / None：一律放行。
    - 缺數據（avg_turnover_20d 與 turnover_today 皆缺值或非有限數）：不誤殺，回傳 (True, 'missing_turnover_data_allowed')。
    - 若近 20 日均額或當日成交額明確低於門檻：過濾並回傳原因碼。
    """
    if not is_smallcap:
        return True, None
    if min_turnover_hkd is None or isinstance(min_turnover_hkd, bool):
        return True, None
    try:
        floor = float(min_turnover_hkd)
    except (TypeError, ValueError):
        return True, None
    if not math.isfinite(floor) or floor <= 0.0:
        return True, None

    avg_ok = (
        avg_turnover_20d is not None
        and isinstance(avg_turnover_20d, (int, float))
        and not isinstance(avg_turnover_20d, bool)
        and math.isfinite(avg_turnover_20d)
        and avg_turnover_20d >= 0.0
    )
    today_ok = (
        turnover_today is not None
        and isinstance(turnover_today, (int, float))
        and not isinstance(turnover_today, bool)
        and math.isfinite(turnover_today)
        and turnover_today >= 0.0
    )

    if not avg_ok and not today_ok:
        return True, "missing_turnover_data_allowed"

    if avg_ok and float(avg_turnover_20d) < floor:
        return False, "below_smallcap_min_turnover_20d"
    if today_ok and float(turnover_today) < floor:
        return False, "below_smallcap_min_turnover_today"
    return True, None


def get_hk_universe(extra_universe_path: Optional[str] = None) -> Dict[str, Tuple[str, str]]:
    """
    載入港股主要藍籌與高流動性中型股清單，並合併去重：
    1) HK_MAJOR_STOCKS 內置核心清單
    2) Wikipedia 最新恒指成份股
    3) 可選本地補充清單（預設 docs/data/hk_extra_universe.json）
    回傳：{yf_ticker: (company_name, "HKEX")}
    """
    universe: Dict[str, Tuple[str, str]] = {}
    for ticker, name in HK_MAJOR_STOCKS.items():
        norm = _normalize_hk_ticker(ticker) or ticker
        if norm not in universe:
            universe[norm] = (name, "HKEX")

    hsi_html = _http_get_with_retry("https://en.wikipedia.org/wiki/Hang_Seng_Index")
    if hsi_html:
        try:
            soup = BeautifulSoup(hsi_html, "html.parser")
            added = 0
            for table in soup.find_all("table", {"class": "wikitable"}):
                header_row = table.find("tr")
                if not header_row:
                    continue
                headers = [th.get_text(strip=True).lower() for th in header_row.find_all(["th", "td"])]
                ticker_idx = next(
                    (i for i, h in enumerate(headers) if "ticker" in h or "code" in h),
                    None,
                )
                name_idx = next(
                    (i for i, h in enumerate(headers) if "name" in h or "company" in h),
                    None,
                )
                if ticker_idx is not None and name_idx is not None:
                    for row in table.find_all("tr")[1:]:
                        cols = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
                        if len(cols) > max(ticker_idx, name_idx):
                            match = re.search(r"\d{1,5}", cols[ticker_idx])
                            if not match:
                                continue
                            yf_sym = _normalize_hk_ticker(match.group(0))
                            if not yf_sym:
                                continue
                            if yf_sym not in universe:
                                universe[yf_sym] = (cols[name_idx].strip() or yf_sym, "HKEX")
                                added += 1
            if added > 0:
                logger.info("已從 Wikipedia 補充最新恒指成份股：%d 隻", added)
        except Exception as exc:
            logger.warning("補充恒指成份股失敗（已使用內置完整名單）：%s", exc)

    extra_stocks = _load_local_hk_extra_universe(extra_universe_path)
    if extra_stocks:
        extra_added = 0
        for yf_sym, name in extra_stocks.items():
            if yf_sym not in universe:
                universe[yf_sym] = (name or yf_sym, "HKEX")
                extra_added += 1
            elif name and (not universe[yf_sym][0] or universe[yf_sym][0] == yf_sym):
                universe[yf_sym] = (name, "HKEX")
        logger.info("已載入本地港股補充清單：共 %d 隻（去重後新增 %d 隻）", len(extra_stocks), extra_added)

    logger.info("港股掃描股票池總數：%d 隻", len(universe))
    return universe


# ---------------------------------------------------------------------------
# Market Data Downloading (Batched, Delayed, Retried)
# ---------------------------------------------------------------------------
def _extract_ticker_df(raw: pd.DataFrame, ticker: str, single_mode: bool) -> Optional[pd.DataFrame]:
    """安全從 yf.download 結果中提取單一股票的 OHLCV DataFrame。"""
    if raw is None or raw.empty:
        return None

    try:
        if isinstance(raw.columns, pd.MultiIndex):
            level0 = raw.columns.get_level_values(0)
            level1 = raw.columns.get_level_values(1)
            if ticker in level0:
                df = raw[ticker].copy()
            elif ticker in level1:
                df = raw.xs(ticker, axis=1, level=1).copy()
            else:
                return None
        elif single_mode:
            df = raw.copy()
        else:
            return None
    except Exception:
        return None

    required_cols = ["Open", "High", "Low", "Close", "Volume"]
    if not all(col in df.columns for col in required_cols):
        return None

    df = df[required_cols].dropna(subset=["Open", "High", "Close", "Volume"])
    df = df.sort_index()
    if df.empty:
        return None
    return df


def download_market_data(
    tickers: List[str],
    batch_size: int = 50,
    delay: float = 1.2,
    max_retries: int = 3,
) -> Dict[str, pd.DataFrame]:
    """分批下載 2 年日線數據，加入隨機延遲與指數退避重試以避免被封鎖。"""
    # 預先初始化快取目錄，避免多執行緒同時建立資料夾產生警告
    try:
        cache_dir = os.path.join(tempfile.gettempdir(), "auto_stock_screener_yf_cache")
        os.makedirs(cache_dir, exist_ok=True)
        if hasattr(yf, "set_tz_cache_location"):
            yf.set_tz_cache_location(cache_dir)
    except Exception:
        pass

    data_map: Dict[str, pd.DataFrame] = {}
    total_batches = (len(tickers) + batch_size - 1) // batch_size

    for batch_idx in range(total_batches):
        start = batch_idx * batch_size
        batch = tickers[start : start + batch_size]
        logger.info(
            "正在下載第 %d/%d 批數據（%d 隻股票）...",
            batch_idx + 1,
            total_batches,
            len(batch),
        )

        raw = None
        for attempt in range(1, max_retries + 1):
            try:
                raw = yf.download(
                    tickers=batch,
                    period="2y",
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=True,
                    threads=8,
                    progress=False,
                )
                if raw is not None and not raw.empty:
                    break
                raise ValueError("yfinance 回傳空數據")
            except Exception as exc:
                wait_sec = (2 ** attempt) + random.uniform(0.5, 1.5)
                logger.warning(
                    "第 %d 批下載失敗 (第 %d/%d 次)：%s，%.1f 秒後重試...",
                    batch_idx + 1,
                    attempt,
                    max_retries,
                    exc,
                    wait_sec,
                )
                if attempt < max_retries:
                    time.sleep(wait_sec)

        if raw is not None and not raw.empty:
            single_mode = len(batch) == 1
            for ticker in batch:
                df = _extract_ticker_df(raw, ticker, single_mode)
                if df is not None:
                    data_map[ticker] = df

        if batch_idx < total_batches - 1:
            sleep_sec = delay + random.uniform(0.2, 0.7)
            time.sleep(sleep_sec)

    logger.info("成功取得有效歷史數據：%d / %d 隻股票", len(data_map), len(tickers))
    return data_map


# ---------------------------------------------------------------------------
# 5-Dimension Volume-Price Resonance Strategy
# ---------------------------------------------------------------------------
def _determine_latest_market_date(data_map: Dict[str, pd.DataFrame]) -> Optional[pd.Timestamp]:
    """找出市場多數活躍股票的最新共同交易日，避免長期停牌或退市股產生過時訊號。"""
    if not data_map:
        return None
    last_dates = [pd.Timestamp(df.index[-1]).normalize() for df in data_map.values() if not df.empty]
    if not last_dates:
        return None
    most_common_date, _ = Counter(last_dates).most_common(1)[0]
    return most_common_date


def compute_hk_liquidity_metrics(
    df: Optional[pd.DataFrame],
    min_avg_turnover_20d: Optional[float] = None,
    window: int = 20,
) -> Dict[str, object]:
    """
    計算港股成交額與流動性指標（以 Volume * Close 估算近 20 日均額及當日成交額）。
    當 min_avg_turnover_20d > 0 時同步檢查是否達標；未設門檻時僅提供分級與顯示。
    """
    threshold = float(min_avg_turnover_20d) if (min_avg_turnover_20d is not None and min_avg_turnover_20d > 0) else None
    if df is None or df.empty or not {"Close", "Volume"}.issubset(df.columns):
        return {
            "avgTurnover20d": None,
            "turnoverToday": None,
            "liquidityTier": None,
            "liquidityLabelZh": None,
            "passesLiquidity": threshold is None,
        }

    close_s = pd.to_numeric(df["Close"], errors="coerce")
    vol_s = pd.to_numeric(df["Volume"], errors="coerce")
    turnover_s = (close_s * vol_s).replace([np.inf, -np.inf], np.nan).dropna()
    turnover_s = turnover_s[turnover_s >= 0]
    if turnover_s.empty:
        return {
            "avgTurnover20d": None,
            "turnoverToday": None,
            "liquidityTier": None,
            "liquidityLabelZh": None,
            "passesLiquidity": threshold is None,
        }

    avg_20d = float(turnover_s.tail(window).mean())
    today_to = float(turnover_s.iloc[-1])

    if avg_20d >= HK_LIQUIDITY_HIGH_HKD:
        tier, label_zh = "HIGH", "高流動性"
    elif avg_20d >= HK_LIQUIDITY_MEDIUM_HKD:
        tier, label_zh = "MEDIUM", "中流動性"
    else:
        tier, label_zh = "LOW", "偏低流動性"

    passes = True if threshold is None else (avg_20d >= threshold)
    return {
        "avgTurnover20d": round(avg_20d, 2),
        "turnoverToday": round(today_to, 2),
        "liquidityTier": tier,
        "liquidityLabelZh": label_zh,
        "passesLiquidity": passes,
    }


def _format_hk_turnover(amount: Optional[float]) -> str:
    """將港元成交額格式化為易讀字串（如 HK$1.25億、HK$3,420萬）。"""
    if amount is None or not np.isfinite(amount):
        return "--"
    if amount >= 100_000_000.0:
        return f"HK${amount / 100_000_000.0:.2f}億"
    if amount >= 10_000.0:
        return f"HK${amount / 10_000.0:,.0f}萬"
    return f"HK${amount:,.0f}"


def check_five_dimensions(
    df: pd.DataFrame,
    min_close_pos: float = 0.60,
    min_avg_turnover_20d: Optional[float] = None,
) -> Optional[Tuple[float, float, float, str, float, float, bool]]:
    """
    嚴格檢查單一股票最新一個交易日是否同時滿足五維量價共振條件（附收市強度防長上影線假突破過濾）。
    可選擇性啟用 min_avg_turnover_20d（近 20 日均額門檻）；預設 None 保留原有五維共振邏輯。
    若通過，回傳 (close_t, pct_change, vol_ratio, trade_date_str, close_pos, ema50_ext_pct, is_overextended)；
    否則回傳 None。
    """
    # 需要至少 201 根 K 線以確保 SMA(200) 及過去 20 日窗格完整有效
    if len(df) < 201:
        return None

    close_series = df["Close"].astype(float)
    open_series = df["Open"].astype(float)
    high_series = df["High"].astype(float)
    low_series = df["Low"].astype(float)
    vol_series = df["Volume"].astype(float)

    ema50 = close_series.ewm(span=50, adjust=False).mean()
    sma200 = close_series.rolling(window=200).mean()

    close_t = float(close_series.iloc[-1])
    open_t = float(open_series.iloc[-1])
    high_t = float(high_series.iloc[-1])
    low_t = float(low_series.iloc[-1])
    vol_t = float(vol_series.iloc[-1])
    close_prev = float(close_series.iloc[-2])

    ema50_t = float(ema50.iloc[-1])
    sma200_t = float(sma200.iloc[-1])

    # 過去 20 個交易日（不含當日）：iloc[-21:-1] 共 20 個交易日
    prev_20_high = float(high_series.iloc[-21:-1].max())
    prev_20_vol_avg = float(vol_series.iloc[-21:-1].mean())

    # 突破前 3 個交易日（不含當日）：iloc[-4:-1] 共 3 個交易日
    pre_3_vol_avg = float(vol_series.iloc[-4:-1].mean())

    values = [
        close_t,
        open_t,
        high_t,
        low_t,
        vol_t,
        close_prev,
        ema50_t,
        sma200_t,
        prev_20_high,
        prev_20_vol_avg,
        pre_3_vol_avg,
    ]
    if any(np.isnan(v) or np.isinf(v) for v in values):
        return None
    if close_prev <= 0 or prev_20_vol_avg <= 0 or vol_t <= 0:
        return None

    # 條件 1：長線多頭趨勢 — 收市價 > EMA(50) 且 EMA(50) > SMA(200)
    cond_1 = (close_t > ema50_t) and (ema50_t > sma200_t)
    if not cond_1:
        return None

    # 條件 2：價格上升動能 — 當日升幅 > 0%（收市價 > 昨日收市價），且收市價 > 開市價（陽燭）
    # 並強化防長上影線假突破：收市位置須處於全日波幅上 40%（close_pos >= 0.60）
    candle_meta = evaluate_candle_and_extension(
        open_t=open_t,
        high_t=high_t,
        low_t=low_t,
        close_t=close_t,
        ema50_t=ema50_t,
        min_close_pos=min_close_pos,
    )
    cond_2 = (close_t > close_prev) and (close_t > open_t) and bool(candle_meta["isStrongClose"])
    if not cond_2:
        return None

    # 條件 3：突破前高阻力 — 收市價 > 過去 20 個交易日（不含當日）的最高價
    cond_3 = close_t > prev_20_high
    if not cond_3:
        return None

    # 條件 4：機構放量異動 — 當日成交量 >= 過去 20 日平均成交量的 1.5 倍
    vol_ratio = vol_t / prev_20_vol_avg
    cond_4 = vol_t >= 1.5 * prev_20_vol_avg
    if not cond_4:
        return None

    # 條件 5：突破前縮量蓄勢（VCP）— 突破前 3 個交易日的平均成交量 < 當時的 20 日平均成交量
    cond_5 = pre_3_vol_avg < prev_20_vol_avg
    if not cond_5:
        return None

    # 可選流動性門檻：近 20 日平均成交額（Volume * Close）
    if min_avg_turnover_20d is not None and min_avg_turnover_20d > 0:
        avg_turnover_20d = float((close_series * vol_series).iloc[-20:].mean())
        if np.isnan(avg_turnover_20d) or np.isinf(avg_turnover_20d) or avg_turnover_20d < min_avg_turnover_20d:
            return None

    pct_change = ((close_t - close_prev) / close_prev) * 100.0
    trade_date_str = pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d")
    return (
        close_t,
        pct_change,
        vol_ratio,
        trade_date_str,
        float(candle_meta["closePos"]),
        float(candle_meta["ema50ExtPct"]),
        bool(candle_meta["isOverextended"]),
    )


def check_hk_bear_breakdown(
    df: pd.DataFrame,
    max_close_pos: float = 0.40,
) -> Optional[Tuple[float, float, float, str, float, float]]:
    """
    港股「做淡破位（Bear Breakdown）」影子掃描條件（與做多五維共振完全分離）：
    1. 空頭趨勢：收市價 < EMA(50) 且 EMA(50) < SMA(200)
    2. 弱勢陰燭：收市價 < 昨日收市價、收市價 < 開市價，且收市位置 <= max_close_pos（防長下影線假跌破）
    3. 跌穿前低：收市價 < 過去 20 個交易日（不含當日）最低價
    4. 放量破位：當日成交量 >= 過去 20 日均量的 1.3 倍
    5. 流動性底線：近 20 日均成交額 >= HK$20,000,000
    若通過，回傳 (close_t, pct_change, vol_ratio, trade_date_str, close_pos, avg_turnover_20d_m)；否則回傳 None。
    """
    if df is None or len(df) < 201:
        return None

    close_series = df["Close"].astype(float)
    open_series = df["Open"].astype(float)
    high_series = df["High"].astype(float)
    low_series = df["Low"].astype(float)
    vol_series = df["Volume"].astype(float)

    ema50 = close_series.ewm(span=50, adjust=False).mean()
    sma200 = close_series.rolling(window=200).mean()

    close_t = float(close_series.iloc[-1])
    open_t = float(open_series.iloc[-1])
    high_t = float(high_series.iloc[-1])
    low_t = float(low_series.iloc[-1])
    vol_t = float(vol_series.iloc[-1])
    close_prev = float(close_series.iloc[-2])

    ema50_t = float(ema50.iloc[-1])
    sma200_t = float(sma200.iloc[-1])

    # 過去 20 個交易日（不含當日）：iloc[-21:-1]
    prev_20_low = float(low_series.iloc[-21:-1].min())
    prev_20_vol_avg = float(vol_series.iloc[-21:-1].mean())
    avg_turnover_20d = float((close_series * vol_series).iloc[-20:].mean())

    values = [
        close_t,
        open_t,
        high_t,
        low_t,
        vol_t,
        close_prev,
        ema50_t,
        sma200_t,
        prev_20_low,
        prev_20_vol_avg,
        avg_turnover_20d,
    ]
    if any(np.isnan(v) or np.isinf(v) for v in values):
        return None
    if close_t <= 0 or close_prev <= 0 or prev_20_vol_avg <= 0 or vol_t <= 0:
        return None

    # 條件 1（空頭趨勢）：收市價 < EMA(50) 且 EMA(50) < SMA(200)
    if not ((close_t < ema50_t) and (ema50_t < sma200_t)):
        return None

    # 條件 2（弱勢陰燭）：收市價 < 昨日收市價、收市價 < 開市價，且收市位置處於全日波幅下 40%
    if not ((close_t < close_prev) and (close_t < open_t)):
        return None
    day_rng = max(0.0, high_t - low_t)
    close_pos_raw = ((close_t - low_t) / day_rng) if day_rng > 1e-8 else 0.0
    if close_pos_raw > max_close_pos:
        return None

    # 條件 3（跌穿前低）：收市價 < 過去 20 個交易日（不含當日）最低價
    if not (close_t < prev_20_low):
        return None

    # 條件 4（放量破位）：當日成交量 >= 過去 20 日均量的 1.3 倍
    vol_ratio = vol_t / prev_20_vol_avg
    if vol_t < HK_BEAR_MIN_VOL_RATIO * prev_20_vol_avg:
        return None

    # 條件 5（流動性底線）：近 20 日均成交額 >= HK$20,000,000
    if avg_turnover_20d < HK_BEAR_MIN_AVG_TURNOVER_HKD:
        return None

    pct_change = ((close_t - close_prev) / close_prev) * 100.0
    trade_date_str = pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d")
    avg_turnover_20d_m = round(avg_turnover_20d / 1_000_000.0, 2)
    return (
        close_t,
        pct_change,
        vol_ratio,
        trade_date_str,
        round(close_pos_raw, 2),
        avg_turnover_20d_m,
    )


# ---------------------------------------------------------------------------
# Metadata & TradingView URL Builder
# ---------------------------------------------------------------------------
def build_tradingview_url(ticker: str, market: str, exchange_hint: str = "") -> str:
    """建立一鍵跳轉 TradingView 超連結。"""
    if market == "HK":
        norm_hk = _normalize_hk_ticker(ticker)
        if norm_hk:
            code_num = int(norm_hk[:-3])
            return f"https://www.tradingview.com/chart/?symbol=HKEX:{code_num}"
        digits = re.sub(r"\D+", "", str(ticker or "")).lstrip("0")
        if digits:
            return f"https://www.tradingview.com/chart/?symbol=HKEX:{digits}"
        return "https://www.tradingview.com/chart/"

    # 美股：Yahoo Finance 用 '-'（如 BRK-B），TradingView 用 '.'（如 BRK.B）
    tv_symbol = ticker.replace("-", ".")
    tv_exchange = EXCHANGE_TO_TV.get(exchange_hint.upper(), "")
    if tv_exchange:
        return f"https://www.tradingview.com/chart/?symbol={tv_exchange}:{tv_symbol}"
    return f"https://www.tradingview.com/chart/?symbol={tv_symbol}"


def enrich_candidate_metadata(
    ticker: str,
    market: str,
    fallback_name: str,
    exchange_hint: str,
) -> Tuple[str, str]:
    """僅針對通過篩選的少數股票查詢精準交易所與公司名稱，避免大量 API 請求。"""
    name = fallback_name
    resolved_exchange = exchange_hint

    if market == "US" or not name or name == ticker:
        try:
            info = yf.Ticker(ticker).info or {}
            if not name or name == ticker:
                name = info.get("shortName") or info.get("longName") or ticker
            if market == "US" and not resolved_exchange:
                ex = str(info.get("exchange") or "").upper()
                resolved_exchange = EXCHANGE_TO_TV.get(ex, "")
            time.sleep(0.3)
        except Exception as exc:
            logger.debug("補充 %s 元資料時略過錯誤：%s", ticker, exc)

    tv_url = build_tradingview_url(ticker, market, resolved_exchange)
    return name, tv_url


# ---------------------------------------------------------------------------
# HK Options Whitelist & OTM Guidance (HK Market Only)
# ---------------------------------------------------------------------------
def _hkex_strike_step(price: float) -> float:
    """港交所常見股票期權行權價間距。"""
    if price < 2.0:
        return 0.10
    if price < 5.0:
        return 0.20
    if price < 10.0:
        return 0.25
    if price < 20.0:
        return 0.50
    if price < 50.0:
        return 1.0
    if price < 100.0:
        return 2.5
    if price < 200.0:
        return 5.0
    return 10.0


def _round_hkex_strike(target: float, ref_price: float) -> float:
    """按港股常見行權價間距取整。"""
    step = _hkex_strike_step(ref_price)
    return round(round(target / step) * step, 2)


def _format_hk_strike(strike: float) -> str:
    """格式化港幣行權價（如 HK$420 或 HK$6.25）。"""
    if abs(strike - round(strike)) < 1e-6:
        return f"HK${int(round(strike))}"
    return f"HK${strike:.2f}".rstrip("0").rstrip(".")


def _coerce_hk_ref_date(ref_date: object) -> date:
    """安全轉換港股參考日期（支援 date / datetime / Timestamp / ISO 字串 / NaT / None；非午夜帶時區時間轉為 HKT）。"""
    if ref_date is None:
        return datetime.now(HKT).date()
    try:
        if ref_date != ref_date or type(ref_date).__name__ == "NaTType":
            return datetime.now(HKT).date()
    except Exception:
        return datetime.now(HKT).date()

    if isinstance(ref_date, datetime):
        try:
            if ref_date.tzinfo is not None:
                offset = ref_date.utcoffset()
                if (
                    offset == timedelta(0)
                    and ref_date.hour == 0
                    and ref_date.minute == 0
                    and ref_date.second == 0
                    and ref_date.microsecond == 0
                ):
                    return ref_date.date()
                return ref_date.astimezone(HKT).date()
            return ref_date.date()
        except Exception:
            return datetime.now(HKT).date()

    if isinstance(ref_date, date):
        return ref_date

    if hasattr(ref_date, "to_pydatetime") and callable(getattr(ref_date, "to_pydatetime")):
        try:
            py_dt = ref_date.to_pydatetime()
            if isinstance(py_dt, datetime):
                return _coerce_hk_ref_date(py_dt)
        except Exception:
            return datetime.now(HKT).date()

    if hasattr(ref_date, "date") and callable(getattr(ref_date, "date")):
        try:
            d = ref_date.date()
            if isinstance(d, date):
                return d
        except Exception:
            return datetime.now(HKT).date()

    if isinstance(ref_date, str):
        s = ref_date.strip()
        if not s:
            return datetime.now(HKT).date()
        if "T" in s or " " in s:
            iso_candidate = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
            try:
                parsed_dt = datetime.fromisoformat(iso_candidate)
                return _coerce_hk_ref_date(parsed_dt)
            except ValueError:
                pass
        parsed = parse_iso_date(s)
        if parsed is not None:
            return parsed
    return datetime.now(HKT).date()


def _safe_hk_round(val: object, ndigits: int = 2) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return round(num, ndigits) if math.isfinite(num) else None
    return None


def _compute_hk_stop_loss_pct(
    close_price: object,
    stop_loss: object,
    direction: str = "LONG",
    max_pct: float = HK_MAX_STOP_LOSS_PCT,
) -> Optional[float]:
    """安全計算止損距離百分比，嚴格過濾 None/NaN/Inf/0/負值/倒掛/極端異常值（有效區間 (0, max_pct]）。"""
    if (
        close_price is None
        or stop_loss is None
        or isinstance(close_price, bool)
        or isinstance(stop_loss, bool)
        or not isinstance(close_price, (int, float))
        or not isinstance(stop_loss, (int, float))
    ):
        return None
    c_val = float(close_price)
    sl_val = float(stop_loss)
    if not (math.isfinite(c_val) and math.isfinite(sl_val)):
        return None
    if c_val <= 0.0 or sl_val <= 0.0:
        return None

    if direction == "SHORT":
        if sl_val <= c_val:
            return None
        raw_pct = ((sl_val - c_val) / c_val) * 100.0
    else:
        if sl_val >= c_val:
            return None
        raw_pct = ((c_val - sl_val) / c_val) * 100.0

    if not math.isfinite(raw_pct):
        return None
    pct = round(raw_pct, 2)
    upper = min(float(max_pct), 100.0)
    if pct <= 0.0 or pct >= 100.0 or pct > upper:
        return None
    return pct


def _sanitize_json_payload(obj: object) -> object:
    """遞迴清除非有限浮點數（NaN/Inf -> None），確保輸出嚴格合規 JSON。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_payload(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_payload(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json_payload(v) for v in obj]
    return obj


def _hkex_monthly_expiry_date(year: int, month: int) -> date:
    """計算港交所股票期權當月到期日（當月倒數第二個營業日，Mon–Fri 近似）。"""
    last_day = calendar.monthrange(year, month)[1]
    weekdays = [
        date(year, month, d)
        for d in range(1, last_day + 1)
        if date(year, month, d).weekday() < 5
    ]
    return weekdays[-2]


def _suggest_hkex_expiry_month(ref_date: date) -> Tuple[str, int]:
    """
    計算約 21–45 DTE 的港股期權建議到期月份（下月或下下月合約優先；若當月仍具 21–45 DTE 亦納入比較）。
    回傳：(顯示文字如 '2027年1月合約（下月，約 47 DTE）', dte)
    """
    ref_dt = _coerce_hk_ref_date(ref_date)
    rel_names = {0: "即月", 1: "下月", 2: "下下月", 3: "遠月"}
    options: List[Tuple[int, int, int, int]] = []  # (offset, year, month, dte)

    for offset in (1, 2, 0, 3):
        total_months = (ref_dt.year * 12 + (ref_dt.month - 1)) + offset
        yr = total_months // 12
        mo = (total_months % 12) + 1
        exp_dt = _hkex_monthly_expiry_date(yr, mo)
        dte = (exp_dt - ref_dt).days
        if dte >= 14:
            options.append((offset, yr, mo, dte))

    # 1. 優先選擇落在 21–45 DTE 內且為下月/下下月的合約
    next_in_window = [o for o in options if o[0] in (1, 2) and 21 <= o[3] <= 45]
    if next_in_window:
        chosen = min(next_in_window, key=lambda o: abs(o[3] - 33))
    else:
        # 2. 次選：任一落在 21–45 DTE 內的合約
        any_in_window = [o for o in options if 21 <= o[3] <= 45]
        if any_in_window:
            chosen = min(any_in_window, key=lambda o: abs(o[3] - 33))
        else:
            # 3. 若因月中日期導致下月略超 45 天（如 46–50 天），選最接近 21–45 天區間的下月或下下月合約
            next_pool = [o for o in options if o[0] in (1, 2) and o[3] >= 21] or options
            chosen = min(next_pool, key=lambda o: abs(o[3] - 33))

    offset, yr, mo, dte = chosen
    rel_label = rel_names.get(offset, "下月")
    return f"{yr}年{mo}月合約（{rel_label}，約 {dte} DTE）", dte


def build_hk_option_guidance(ticker: str, close_price: float, ref_date: date) -> HKOptionGuidance:
    """根據港股是否屬於 Top 30 期權白名單，生成對應的輕微價外 Call 參考位、操作提示與月尾結算警示。"""
    norm_ticker = _normalize_hk_ticker(ticker)
    if not norm_ticker or norm_ticker not in HK_TOP30_OPTIONS_WHITELIST:
        return HKOptionGuidance(in_whitelist=False)

    ref_dt = _coerce_hk_ref_date(ref_date)

    strike_low: Optional[float] = None
    strike_high: Optional[float] = None
    if (
        isinstance(close_price, (int, float))
        and not isinstance(close_price, bool)
        and math.isfinite(close_price)
        and close_price > 0.0
    ):
        c_val = float(close_price)
        step = _hkex_strike_step(c_val)
        strike_low = _round_hkex_strike(c_val * 1.02, c_val)
        strike_high = _round_hkex_strike(c_val * 1.06, c_val)

        # 確保輕微價外下界嚴格高於收市價（+1e-9 修正二進位浮點誤差如 0.30 / 0.10 = 2.9999999999999996）
        if strike_low <= c_val:
            strike_low = round((math.floor((c_val / step) + 1e-9) + 1) * step, 2)
        if strike_high < strike_low:
            strike_high = strike_low

    expiry_label, dte = _suggest_hkex_expiry_month(ref_dt)
    clean_dte: Optional[int] = (
        int(dte)
        if (isinstance(dte, (int, float)) and not isinstance(dte, bool) and math.isfinite(dte))
        else None
    )

    settlement_warning: Optional[str] = None
    if clean_dte is not None and 0 <= clean_dte <= HK_SETTLEMENT_WARN_DAYS:
        settlement_warning = f"接近月結（剩餘 {clean_dte} 日），留意時間值加速衰減與轉倉"
    else:
        curr_expiry = _hkex_monthly_expiry_date(ref_dt.year, ref_dt.month)
        days_to_month_end = (curr_expiry - ref_dt).days
        if 0 <= days_to_month_end <= HK_SETTLEMENT_WARN_DAYS:
            settlement_warning = f"接近月結（剩餘 {days_to_month_end} 日），留意時間值加速衰減與轉倉"

    return HKOptionGuidance(
        in_whitelist=True,
        strike_low=strike_low,
        strike_high=strike_high,
        expiry_label=expiry_label,
        dte=clean_dte if (clean_dte is not None and clean_dte >= 0) else None,
        settlement_warning=settlement_warning,
    )


# ---------------------------------------------------------------------------
# US Options Analytics & Unusual Call Radar (US Market Only)
# ---------------------------------------------------------------------------
UNUSUAL_MIN_VOL_OI = 1.5
UNUSUAL_MIN_NOTIONAL_USD = 100_000.0
UNUSUAL_MIN_OI = 10
SMALL_OTM_MIN_MONEYNESS = 1.02
SMALL_OTM_MAX_MONEYNESS = 1.08
SMALL_OTM_MIN_DTE = 14
SMALL_OTM_MAX_DTE = 35
SMALL_OTM_MAX_PRICE_USD = 3.50
SMALL_OTM_MIN_VOLUME = 500
SMALL_OTM_MIN_VOL_OI = 2.0
SMALL_OTM_MIN_NOTIONAL_USD = 50_000.0
US_OPT_PREFERRED_SPREAD_PCT = 20.0
US_OPT_MAX_SPREAD_PCT = 50.0
US_OPT_MAX_IV_RAW = 50.0
US_RADAR_TOP_N = 5
US_RADAR_MAX_WORKERS = 8
US_RADAR_TIME_BUDGET_SEC = 130.0


def _is_finite_positive(val: object) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        num = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and num > 0.0


def _is_finite_nonneg(val: object) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        num = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and num >= 0.0


def _sanitize_positive_float(val: object) -> Optional[float]:
    if not _is_finite_positive(val):
        return None
    return float(val)


def _clean_numeric_col(df: pd.DataFrame, col: str, default: float = 0.0) -> pd.Series:
    """Extract numeric column safely (handling missing column, NaN, and ±inf)."""
    if col not in df.columns:
        return pd.Series([default] * len(df), index=df.index)
    num = pd.to_numeric(df[col], errors="coerce")
    if hasattr(num, "replace"):
        num = num.replace([np.inf, -np.inf], np.nan)
    return num.fillna(default)


def _parse_iv_pct(raw_iv: object) -> Optional[float]:
    """Convert raw decimal implied volatility (e.g. 0.45 -> 45.0%) with strict defensive guards."""
    if raw_iv is None or isinstance(raw_iv, bool):
        return None
    try:
        iv_val = float(raw_iv)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(iv_val) or iv_val <= 0.01 or iv_val > US_OPT_MAX_IV_RAW:
        return None
    return round(iv_val * 100.0, 1)


def _quote_liquidity_tier(q: Dict[str, object]) -> int:
    """3-tier liquidity priority: tight/normal two-sided (2) > lastPrice fallback (1) > wide (0)."""
    sp = q.get("spreadPct")
    if sp is None:
        return 1
    try:
        sp_val = float(sp)
    except (TypeError, ValueError):
        return 1
    if not math.isfinite(sp_val):
        return 0
    return 2 if sp_val <= US_OPT_PREFERRED_SPREAD_PCT else 0


def _normalize_us_ref_date(ref_date: Optional[object]) -> date:
    parsed = parse_iso_date(ref_date)
    return parsed if parsed is not None else us_market_today()


def _fetch_next_earnings_date(ticker: str, ref_date: date) -> Optional[str]:
    """安全抓取下一次美股財報日（YYYY-MM-DD），失敗回傳 None，絕不阻塞主流程。"""
    ref_dt = _normalize_us_ref_date(ref_date)
    try:
        tk = yf.Ticker(ticker)
        cal = tk.calendar
        candidates: List[date] = []
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
            items = ed if isinstance(ed, (list, tuple)) else [ed]
            for item in items:
                dt = parse_iso_date(item)
                if dt is not None:
                    candidates.append(dt)
        elif hasattr(cal, "loc") and not getattr(cal, "empty", True):
            if "Earnings Date" in cal.index:
                vals = cal.loc["Earnings Date"]
                val_iter = vals if (hasattr(vals, "__iter__") and not isinstance(vals, (str, bytes))) else [vals]
                for v in val_iter:
                    dt = parse_iso_date(v)
                    if dt is not None:
                        candidates.append(dt)
        future = sorted(d for d in candidates if d >= ref_dt)
        if future:
            return future[0].isoformat()
    except Exception as exc:
        logger.debug("略過 %s 財報日讀取：%s", ticker, exc)
    return None


def _compute_universe_backtest(data_map: Dict[str, pd.DataFrame]) -> Dict[str, object]:
    """利用已下載之 2 年日線數據執行五維量價共振歷史回測（零額外網路請求）。"""
    series_map: Dict[str, Dict[str, List[float]]] = {}
    for ticker, df in data_map.items():
        if df is None or len(df) < 225:
            continue
        series_map[ticker] = {
            "open": df["Open"].astype(float).tolist(),
            "high": df["High"].astype(float).tolist(),
            "low": df["Low"].astype(float).tolist(),
            "close": df["Close"].astype(float).tolist(),
            "volume": df["Volume"].astype(float).tolist(),
        }
    return backtest_five_dim_universe(series_map, min_close_pos=0.60, cooldown_bars=10)


def _compute_hk_bear_backtest(data_map: Dict[str, pd.DataFrame]) -> Dict[str, object]:
    """獨立執行港股「做淡破位」影子策略 2 年歷史回測（完全與做多 backtest 分離）。"""
    series_map: Dict[str, Dict[str, List[float]]] = {}
    for ticker, df in data_map.items():
        if df is None or len(df) < 225:
            continue
        series_map[ticker] = {
            "open": df["Open"].astype(float).tolist(),
            "high": df["High"].astype(float).tolist(),
            "low": df["Low"].astype(float).tolist(),
            "close": df["Close"].astype(float).tolist(),
            "volume": df["Volume"].astype(float).tolist(),
        }
    return backtest_hk_bear_breakdown_universe(
        series_map,
        max_close_pos=0.40,
        min_vol_ratio=HK_BEAR_MIN_VOL_RATIO,
        min_avg_turnover_hkd=HK_BEAR_MIN_AVG_TURNOVER_HKD,
        cooldown_bars=10,
    )

# 網站即時查股核心必收美股與大盤 ETF（確保每日快照皆能直接搜尋分析）
US_CORE_DASHBOARD_TICKERS: List[str] = [
    "SPY", "QQQ", "IWM",
    "NVDA", "AAPL", "MSFT", "TSLA", "META", "AMZN", "GOOGL",
    "AMD", "AVGO", "MU", "PLTR", "NFLX", "ORCL", "CRM", "INTC",
    "COIN", "HOOD", "MSTR", "APP", "ARM", "CRWD", "PANW", "UBER",
    "CMG", "GS", "JPM", "BAC", "LLY", "XOM", "V", "MA", "DIS",
]
US_CORE_TICKER_NAMES: Dict[str, Tuple[str, str]] = {
    "SPY": ("SPDR S&P 500 ETF Trust", "AMEX"),
    "QQQ": ("Invesco QQQ Trust", "NASDAQ"),
    "IWM": ("iShares Russell 2000 ETF", "AMEX"),
}


def _format_strike(strike: float) -> str:
    """格式化期權行使價（如 $40 或 $42.5）。"""
    if abs(strike - round(strike)) < 1e-6:
        return f"${int(round(strike))}"
    return f"${strike:.2f}".rstrip("0").rstrip(".")


def _format_usd(amount: float) -> str:
    """格式化美元估算成交總金額。"""
    return f"${amount:,.0f}"


def _fetch_option_chains_in_window(
    ticker: str,
    ref_date: date,
    min_dte: int,
    max_dte: int,
    max_retries: int = 2,
) -> List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]:
    """
    安全抓取指定股票於 [min_dte, max_dte] 到期區間內的 Call + Put 完整期權鏈（單次請求同時回傳 Call 與 Put）。
    內建請求延遲與錯誤重試，避免觸發 Yahoo Finance 封鎖。
    """
    ticker_obj = yf.Ticker(ticker)
    expirations: Tuple[str, ...] = ()

    for attempt in range(1, max_retries + 1):
        try:
            expirations = ticker_obj.options or ()
            break
        except Exception as exc:
            logger.debug("讀取 %s 期權到期日失敗 (第 %d/%d 次)：%s", ticker, attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(0.5 * attempt + random.uniform(0.1, 0.3))
            else:
                return []

    if not expirations:
        return []

    ref_dt = _normalize_us_ref_date(ref_date)
    target_exps: List[Tuple[str, int]] = []
    for exp_str in expirations:
        exp_date = parse_iso_date(exp_str)
        if exp_date is None:
            continue
        dte = (exp_date - ref_dt).days
        if min_dte <= dte <= max_dte:
            target_exps.append((str(exp_str).strip(), dte))

    if not target_exps:
        return []

    chains: List[Tuple[str, int, pd.DataFrame, pd.DataFrame]] = []
    for idx, (exp_str, dte) in enumerate(target_exps):
        if idx > 0:
            time.sleep(random.uniform(0.08, 0.18))
        for attempt in range(1, max_retries + 1):
            try:
                chain = ticker_obj.option_chain(exp_str)
                if chain is not None:
                    calls_df = chain.calls.copy() if (chain.calls is not None and not chain.calls.empty) else pd.DataFrame()
                    puts_df = chain.puts.copy() if (chain.puts is not None and not chain.puts.empty) else pd.DataFrame()
                    if not calls_df.empty or not puts_df.empty:
                        chains.append((exp_str, dte, calls_df, puts_df))
                break
            except Exception as exc:
                logger.debug(
                    "讀取 %s (%s) 期權鏈失敗 (第 %d/%d 次)：%s",
                    ticker,
                    exp_str,
                    attempt,
                    max_retries,
                    exc,
                )
                if attempt < max_retries:
                    time.sleep(0.6 * attempt + random.uniform(0.1, 0.3))

    return chains


def _fetch_call_chains_in_window(
    ticker: str,
    ref_date: date,
    min_dte: int,
    max_dte: int,
    max_retries: int = 2,
) -> List[Tuple[str, int, pd.DataFrame]]:
    """向下相容包裝：僅回傳 Call 期權鏈清單。"""
    full = _fetch_option_chains_in_window(ticker, ref_date, min_dte, max_dte, max_retries=max_retries)
    return [(exp, dte, calls_df) for exp, dte, calls_df, _ in full if not calls_df.empty]


def _find_top_unusual_call(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: Optional[float] = None,
    min_vol_oi: float = UNUSUAL_MIN_VOL_OI,
    min_notional: float = UNUSUAL_MIN_NOTIONAL_USD,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> Optional[UnusualCallContract]:
    """
    從多組 Call 期權鏈中挑出符合機構大單標準且估算成交總金額最大的一張合約。
    強化風控：
    - 要求 OI >= 10（過濾 OI=1 異常套利/過時報價雜訊）
    - 優先使用 Bid-Ask 中間價計算成交額與單價，過濾倒掛報價（bid > ask）與極寬價差（> max_spread_pct）
    - 標示 IV/HV20 貴平與跨財報 IV Crush 風險
    """
    best: Optional[UnusualCallContract] = None
    best_rank_key: Tuple[int, float] = (-1, -1.0)
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)
    safe_spot = _sanitize_positive_float(spot_price)

    for exp_str, dte, calls_df in chains:
        if dte < 0 or calls_df is None or calls_df.empty:
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(calls_df.columns):
            continue

        df = calls_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)

        mask = (
            (df["strike_num"] > 0)
            & ((df["last_num"] > 0) | ((df["bid_num"] > 0) & (df["ask_num"] >= df["bid_num"])))
            & (df["vol_num"] > 0)
            & (df["oi_num"] >= UNUSUAL_MIN_OI)
        )
        if safe_spot is not None:
            # 排除極深價內套利單（收緊下界至 0.85x）與過遠廢票（上界 1.45x）
            mask = mask & (df["strike_num"] >= safe_spot * 0.85) & (df["strike_num"] <= safe_spot * 1.45)

        valid = df[mask]
        if valid.empty:
            continue

        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)
        for _, row in valid.iterrows():
            vol = float(row["vol_num"])
            oi = float(row["oi_num"])
            if not (math.isfinite(vol) and math.isfinite(oi) and vol > 0 and oi >= UNUSUAL_MIN_OI):
                continue
            vol_oi = vol / oi
            if vol_oi < min_vol_oi:
                continue

            q = evaluate_option_quote(
                row["bid_num"],
                row["ask_num"],
                row["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            eff_price = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or eff_price <= 0:
                continue
            notional = vol * eff_price * 100.0
            if not math.isfinite(notional) or notional < min_notional:
                continue

            liq_tier = _quote_liquidity_tier(q)
            iv_pct = _parse_iv_pct(row["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)

            cand = UnusualCallContract(
                expiry=exp_str,
                strike=float(row["strike_num"]),
                last_price=eff_price,
                volume=int(round(vol)),
                open_interest=int(round(oi)),
                vol_oi_ratio=vol_oi,
                est_notional=notional,
                dte=dte,
                bid=q["bid"],
                ask=q["ask"],
                spread_pct=q["spreadPct"],
                liquidity=str(q["liquidity"]),
                side_bias=str(q["sideBias"]),
                side_bias_zh=str(q["sideBiasZh"]),
                iv_pct=iv_pct,
                iv_hv_ratio=iv_eval["ivHvRatio"],
                iv_verdict_zh=str(iv_eval["ivVerdictZh"]),
                crosses_earnings=bool(earn_eval["crossesEarnings"]),
                earnings_warning=earn_eval["earningsWarning"],
            )
            rank_key = (liq_tier, notional)
            if best is None or rank_key > best_rank_key:
                best = cand
                best_rank_key = rank_key

    return best


def _find_swing_itm_call(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    min_dte: int = 21,
    max_dte: int = 45,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> Optional[SwingCallSuggestion]:
    """
    從 21–45 天到期的 Call 期權鏈中挑出 1 張適合波段跟進的微價內（Slightly ITM）Call 合約。
    目標行使價約為正股收市價的 96.5%（微價內 2%–5%），偏好緊密買賣價差、合理 IV 與避開財報日。
    """
    safe_spot = _sanitize_positive_float(spot_price)
    if safe_spot is None:
        return None

    rows: List[Tuple[float, SwingCallSuggestion]] = []
    fallback_rows: List[Tuple[float, SwingCallSuggestion]] = []
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)

    for exp_str, dte, calls_df in chains:
        if dte < 0 or not (min_dte <= dte <= max_dte) or calls_df is None or calls_df.empty:
            continue
        if not {"strike", "lastPrice"}.issubset(calls_df.columns):
            continue

        df = calls_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)

        itm = df[
            (df["strike_num"] > 0)
            & (df["strike_num"] < safe_spot)
            & ((df["last_num"] > 0) | ((df["bid_num"] > 0) & (df["ask_num"] >= df["bid_num"])))
        ]
        if itm.empty:
            continue

        near_itm = itm[itm["strike_num"] >= safe_spot * 0.88]
        pool = near_itm if not near_itm.empty else itm
        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)

        for _, row in pool.iterrows():
            strike = float(row["strike_num"])
            q = evaluate_option_quote(
                row["bid_num"],
                row["ask_num"],
                row["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            eff_price = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or eff_price <= 0:
                continue
            vol = float(row["vol_num"])
            oi = float(row["oi_num"])
            iv_pct = _parse_iv_pct(row["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)

            strike_dev = abs((strike / safe_spot) - 0.965) * 100.0
            dte_dev = abs(dte - 33) * 0.08
            iv_penalty = 0.0 if iv_pct is not None else 25.0
            if q["spreadPct"] is None:
                spread_penalty = 4.0
            elif float(q["spreadPct"]) > 10.0:
                spread_penalty = float(q["spreadPct"]) * 0.4
            else:
                spread_penalty = 0.0
            earnings_penalty = 8.0 if earn_eval["crossesEarnings"] else 0.0
            score = strike_dev + dte_dev + iv_penalty + spread_penalty + earnings_penalty

            suggestion = SwingCallSuggestion(
                expiry=exp_str,
                strike=strike,
                last_price=eff_price,
                iv_pct=iv_pct,
                dte=dte,
                bid=q["bid"],
                ask=q["ask"],
                spread_pct=q["spreadPct"],
                liquidity=str(q["liquidity"]),
                iv_hv_ratio=iv_eval["ivHvRatio"],
                iv_verdict_zh=str(iv_eval["ivVerdictZh"]),
                strategy_hint=str(iv_eval["strategyHint"]),
                crosses_earnings=bool(earn_eval["crossesEarnings"]),
                earnings_warning=earn_eval["earningsWarning"],
            )

            if oi >= 10 or vol >= 5:
                rows.append((score, suggestion))
            else:
                fallback_rows.append((score, suggestion))

    candidates = rows if rows else fallback_rows
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _find_top_small_otm_call(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> Optional[UnusualCallContract]:
    """
    雷達三（小資金高爆發 OTM 異動榜）專用篩選器：
    - Call 合約且輕微價外：1.02 <= strike / spot_price <= 1.08
    - 到期日 DTE：14 至 35 天
    - 單張合約成本上限：<= $3.50（每張 <= $350 美元）
    - 活躍度底線：Volume >= 500 張、OI >= 10、Vol/OI >= 2.0 倍、估算成交額 >= $50,000
    - 流動性防線：過濾倒掛報價（bid > ask）與極寬買賣價差（> max_spread_pct）
    """
    safe_spot = _sanitize_positive_float(spot_price)
    if safe_spot is None:
        return None

    best: Optional[UnusualCallContract] = None
    best_rank_key: Tuple[int, int, float] = (-1, -1, -1.0)
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)

    for exp_str, dte, calls_df in chains:
        if dte < 0 or not (SMALL_OTM_MIN_DTE <= dte <= SMALL_OTM_MAX_DTE) or calls_df is None or calls_df.empty:
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(calls_df.columns):
            continue

        df = calls_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)
        df["moneyness"] = df["strike_num"] / safe_spot

        valid = df[
            (df["strike_num"] > 0)
            & (df["moneyness"] >= SMALL_OTM_MIN_MONEYNESS)
            & (df["moneyness"] <= SMALL_OTM_MAX_MONEYNESS)
            & (df["vol_num"] >= SMALL_OTM_MIN_VOLUME)
            & (df["oi_num"] >= UNUSUAL_MIN_OI)
        ]
        if valid.empty:
            continue

        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)
        for _, row in valid.iterrows():
            q = evaluate_option_quote(
                row["bid_num"],
                row["ask_num"],
                row["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            eff_price = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or eff_price <= 0 or eff_price > SMALL_OTM_MAX_PRICE_USD:
                continue
            vol = float(row["vol_num"])
            oi = float(row["oi_num"])
            if not (math.isfinite(vol) and math.isfinite(oi) and vol >= SMALL_OTM_MIN_VOLUME and oi >= UNUSUAL_MIN_OI):
                continue
            vol_oi = vol / oi
            notional = vol * eff_price * 100.0
            if not math.isfinite(notional) or vol_oi < SMALL_OTM_MIN_VOL_OI or notional < SMALL_OTM_MIN_NOTIONAL_USD:
                continue

            iv_pct = _parse_iv_pct(row["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)

            cand = UnusualCallContract(
                expiry=exp_str,
                strike=float(row["strike_num"]),
                last_price=eff_price,
                volume=int(round(vol)),
                open_interest=int(round(oi)),
                vol_oi_ratio=vol_oi,
                est_notional=notional,
                dte=dte,
                bid=q["bid"],
                ask=q["ask"],
                spread_pct=q["spreadPct"],
                liquidity=str(q["liquidity"]),
                side_bias=str(q["sideBias"]),
                side_bias_zh=str(q["sideBiasZh"]),
                iv_pct=iv_pct,
                iv_hv_ratio=iv_eval["ivHvRatio"],
                iv_verdict_zh=str(iv_eval["ivVerdictZh"]),
                crosses_earnings=bool(earn_eval["crossesEarnings"]),
                earnings_warning=earn_eval["earningsWarning"],
            )
            rank_key = (_quote_liquidity_tier(q), cand.volume, cand.est_notional)
            if best is None or rank_key > best_rank_key:
                best = cand
                best_rank_key = rank_key

    return best


def _extract_side_unusual_blocks(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    side: str,
    limit: int = 3,
    min_vol_oi: float = UNUSUAL_MIN_VOL_OI,
    min_notional: float = UNUSUAL_MIN_NOTIONAL_USD,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> List[Dict[str, object]]:
    """從 Call 或 Put 期權鏈中擷取最多 limit 筆機構大單異動合約（附 Bid-Ask 價差、主動方向、IV/HV、財報防雷）。"""
    rows: List[Tuple[int, float, Dict[str, object]]] = []
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)
    safe_spot = _sanitize_positive_float(spot_price)

    for exp_str, dte, opt_df in chains:
        if dte < 0 or opt_df is None or opt_df.empty:
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(opt_df.columns):
            continue

        df = opt_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)

        mask = (
            (df["strike_num"] > 0)
            & ((df["last_num"] > 0) | ((df["bid_num"] > 0) & (df["ask_num"] >= df["bid_num"])))
            & (df["vol_num"] > 0)
            & (df["oi_num"] >= UNUSUAL_MIN_OI)
        )
        if safe_spot is not None:
            mask = mask & (df["strike_num"] >= safe_spot * 0.80) & (df["strike_num"] <= safe_spot * 1.45)

        valid = df[mask]
        if valid.empty:
            continue

        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)
        for _, r in valid.iterrows():
            vol = float(r["vol_num"])
            oi = float(r["oi_num"])
            if not (math.isfinite(vol) and math.isfinite(oi) and vol > 0 and oi >= UNUSUAL_MIN_OI):
                continue
            vol_oi = vol / oi
            if vol_oi < min_vol_oi:
                continue
            q = evaluate_option_quote(
                r["bid_num"],
                r["ask_num"],
                r["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            eff_price = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or eff_price <= 0:
                continue
            notional = vol * eff_price * 100.0
            if not math.isfinite(notional) or notional < min_notional:
                continue

            iv_pct = _parse_iv_pct(r["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)
            strike = float(r["strike_num"])
            entry = {
                "side": side,
                "expiry": exp_str,
                "dte": dte,
                "strike": round(strike, 2),
                "lastPrice": round(eff_price, 2),
                "bid": q["bid"],
                "ask": q["ask"],
                "spreadPct": q["spreadPct"],
                "liquidity": q["liquidity"],
                "sideBias": q["sideBias"],
                "sideBiasZh": q["sideBiasZh"],
                "volume": int(round(vol)),
                "openInterest": int(round(oi)),
                "volOiRatio": round(vol_oi, 2),
                "estNotional": round(notional, 0),
                "ivPct": iv_pct,
                "ivHvRatio": iv_eval["ivHvRatio"],
                "ivVerdictZh": iv_eval["ivVerdictZh"],
                "crossesEarnings": bool(earn_eval["crossesEarnings"]),
                "earningsWarning": earn_eval["earningsWarning"],
                "otmPct": round(((strike / safe_spot) - 1.0) * 100.0, 2) if safe_spot is not None else 0.0,
            }
            rows.append((_quote_liquidity_tier(q), notional, entry))

    rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in rows[:limit]]


def _find_swing_itm_put(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    min_dte: int = 21,
    max_dte: int = 45,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> Optional[Dict[str, object]]:
    """從 21–45 天 Put 期權鏈挑出 1 張微價內（strike ≈ spot * 1.035）波段 Put 參考合約。"""
    safe_spot = _sanitize_positive_float(spot_price)
    if safe_spot is None:
        return None
    rows: List[Tuple[float, Dict[str, object]]] = []
    fallback: List[Tuple[float, Dict[str, object]]] = []
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)

    for exp_str, dte, puts_df in chains:
        if dte < 0 or puts_df is None or puts_df.empty or not (min_dte <= dte <= max_dte):
            continue
        if not {"strike", "lastPrice"}.issubset(puts_df.columns):
            continue

        df = puts_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)

        itm = df[
            (df["strike_num"] > safe_spot)
            & ((df["last_num"] > 0) | ((df["bid_num"] > 0) & (df["ask_num"] >= df["bid_num"])))
        ]
        if itm.empty:
            continue
        near = itm[itm["strike_num"] <= safe_spot * 1.12]
        pool = near if not near.empty else itm
        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)

        for _, r in pool.iterrows():
            strike = float(r["strike_num"])
            q = evaluate_option_quote(
                r["bid_num"],
                r["ask_num"],
                r["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            eff_price = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or eff_price <= 0:
                continue
            vol = float(r["vol_num"])
            oi = float(r["oi_num"])
            iv_pct = _parse_iv_pct(r["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)
            if q["spreadPct"] is None:
                spread_pen = 4.0
            elif float(q["spreadPct"]) > 10.0:
                spread_pen = float(q["spreadPct"]) * 0.4
            else:
                spread_pen = 0.0
            earnings_pen = 8.0 if earn_eval["crossesEarnings"] else 0.0
            score = (
                abs((strike / safe_spot) - 1.035) * 100.0
                + abs(dte - 33) * 0.08
                + (0.0 if iv_pct is not None else 25.0)
                + spread_pen
                + earnings_pen
            )
            entry = {
                "side": "PUT",
                "expiry": exp_str,
                "dte": dte,
                "strike": round(strike, 2),
                "lastPrice": round(eff_price, 2),
                "bid": q["bid"],
                "ask": q["ask"],
                "spreadPct": q["spreadPct"],
                "liquidity": q["liquidity"],
                "ivPct": iv_pct,
                "ivHvRatio": iv_eval["ivHvRatio"],
                "ivVerdictZh": iv_eval["ivVerdictZh"],
                "strategyHint": iv_eval["strategyHint"],
                "crossesEarnings": bool(earn_eval["crossesEarnings"]),
                "earningsWarning": earn_eval["earningsWarning"],
                "breakeven": round(strike - eff_price, 2),
            }
            if oi >= 10 or vol >= 5:
                rows.append((score, entry))
            else:
                fallback.append((score, entry))

    pool_res = rows if rows else fallback
    if not pool_res:
        return None
    pool_res.sort(key=lambda item: item[0])
    return pool_res[0][1]


def _extract_small_otm_picks(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    side: str,
    limit: int = 2,
    hv20_pct: Optional[float] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
    max_spread_pct: float = US_OPT_MAX_SPREAD_PCT,
) -> List[Dict[str, object]]:
    """擷取小資金輕微價外 OTM 合約（14–35 DTE、2%–8% OTM、單價 <= $3.50；過濾倒掛與極寬價差，附 IV/HV 與財報防雷）。"""
    safe_spot = _sanitize_positive_float(spot_price)
    if safe_spot is None:
        return []
    strict_rows: List[Tuple[int, Dict[str, object]]] = []
    affordable_rows: List[Tuple[int, Dict[str, object]]] = []
    effective_ref = _normalize_us_ref_date(ref_date)
    safe_hv20 = _sanitize_positive_float(hv20_pct)

    for exp_str, dte, opt_df in chains:
        if dte < 0 or opt_df is None or opt_df.empty or not (SMALL_OTM_MIN_DTE <= dte <= SMALL_OTM_MAX_DTE):
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(opt_df.columns):
            continue

        df = opt_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = _clean_numeric_col(df, "strike", default=0.0)
        df["last_num"] = _clean_numeric_col(df, "lastPrice", default=0.0)
        df["bid_num"] = _clean_numeric_col(df, "bid", default=0.0)
        df["ask_num"] = _clean_numeric_col(df, "ask", default=0.0)
        df["vol_num"] = _clean_numeric_col(df, "volume", default=0.0)
        df["oi_num"] = _clean_numeric_col(df, "openInterest", default=0.0)
        df["iv_num"] = _clean_numeric_col(df, "impliedVolatility", default=np.nan)
        df["moneyness"] = df["strike_num"] / safe_spot

        if side == "CALL":
            m_ok = (df["moneyness"] >= SMALL_OTM_MIN_MONEYNESS) & (df["moneyness"] <= SMALL_OTM_MAX_MONEYNESS)
        else:
            m_ok = (df["moneyness"] <= (1.0 - 0.02)) & (df["moneyness"] >= (1.0 - 0.08))

        valid = df[(df["strike_num"] > 0) & m_ok & (df["vol_num"] >= 20)]
        if valid.empty:
            continue

        earn_eval = check_earnings_crush_risk(exp_str, earnings_date, effective_ref)
        for _, r in valid.iterrows():
            q = evaluate_option_quote(
                r["bid_num"],
                r["ask_num"],
                r["last_num"],
                max_acceptable_spread_pct=max_spread_pct,
            )
            unit_p = float(q["effectivePrice"])
            if q["isCrossed"] or q["isIlliquid"] or unit_p <= 0 or unit_p > SMALL_OTM_MAX_PRICE_USD:
                continue
            vol = float(r["vol_num"])
            oi = float(r["oi_num"])
            if not (math.isfinite(vol) and math.isfinite(oi) and vol >= 20 and oi >= 0):
                continue
            vol_oi = (vol / oi) if oi > 0 else 0.0
            notional = vol * unit_p * 100.0
            if not math.isfinite(notional):
                continue
            iv_pct = _parse_iv_pct(r["iv_num"])
            iv_eval = compute_iv_hv_assessment(iv_pct, safe_hv20)
            is_strict = (
                (vol >= SMALL_OTM_MIN_VOLUME)
                and (oi >= UNUSUAL_MIN_OI)
                and (vol_oi >= SMALL_OTM_MIN_VOL_OI)
                and (notional >= SMALL_OTM_MIN_NOTIONAL_USD)
            )
            entry = {
                "side": side,
                "expiry": exp_str,
                "dte": dte,
                "strike": round(float(r["strike_num"]), 2),
                "lastPrice": round(unit_p, 2),
                "bid": q["bid"],
                "ask": q["ask"],
                "spreadPct": q["spreadPct"],
                "liquidity": q["liquidity"],
                "sideBias": q["sideBias"],
                "sideBiasZh": q["sideBiasZh"],
                "contractCost": round(unit_p * 100.0, 0),
                "volume": int(round(vol)),
                "openInterest": int(round(oi)),
                "volOiRatio": round(vol_oi, 2),
                "estNotional": round(notional, 0),
                "ivPct": iv_pct,
                "ivHvRatio": iv_eval["ivHvRatio"],
                "ivVerdictZh": iv_eval["ivVerdictZh"],
                "crossesEarnings": bool(earn_eval["crossesEarnings"]),
                "earningsWarning": earn_eval["earningsWarning"],
                "strictBurst": is_strict,
            }
            liq_tier = _quote_liquidity_tier(q)
            if is_strict:
                strict_rows.append((liq_tier, entry))
            else:
                affordable_rows.append((liq_tier, entry))

    strict_rows.sort(
        key=lambda item: (item[0], int(item[1]["volume"]), float(item[1]["estNotional"])),
        reverse=True,
    )
    if strict_rows:
        return [item[1] for item in strict_rows[:limit]]
    affordable_rows.sort(
        key=lambda item: (item[0], int(item[1]["volume"]), float(item[1]["volOiRatio"])),
        reverse=True,
    )
    return [item[1] for item in affordable_rows[:limit]]


def _build_ticker_dashboard_profile(
    ticker: str,
    name: str,
    tv_url: str,
    df: pd.DataFrame,
    full_chains: List[Tuple[str, int, pd.DataFrame, pd.DataFrame]],
    is_five_dim: bool = False,
    bench_closes: Optional[List[float]] = None,
    earnings_date: Optional[str] = None,
    ref_date: Optional[date] = None,
) -> Optional[Dict[str, object]]:
    """整合單隻美股的正股技術面（HV/ATR/RS/延伸度）與 Call/Put 期權戰情剖析（含 Call/Put Wall、Max Pain、IV/HV、財報防雷）。"""
    if df is None or len(df) < 21:
        return None

    close_s = df["Close"].astype(float)
    high_s = df["High"].astype(float)
    low_s = df["Low"].astype(float)
    open_s = df["Open"].astype(float)
    vol_s = df["Volume"].astype(float)
    close_t = float(close_s.iloc[-1])
    close_prev = float(close_s.iloc[-2])
    vol_t = float(vol_s.iloc[-1])
    prev_20_vol = float(vol_s.iloc[-21:-1].mean())
    if (
        not all(math.isfinite(x) for x in (close_t, close_prev, vol_t, prev_20_vol))
        or close_t <= 0
        or close_prev <= 0
        or vol_t < 0
        or prev_20_vol <= 0
    ):
        return None

    pct_change = ((close_t - close_prev) / close_prev) * 100.0
    vol_ratio = vol_t / prev_20_vol

    ema50_val = float(close_s.ewm(span=50, adjust=False).mean().iloc[-1]) if len(df) >= 50 else close_t
    sma200_val = float(close_s.rolling(window=200).mean().iloc[-1]) if len(df) >= 200 else float("nan")
    if not np.isnan(sma200_val) and close_t > ema50_val and ema50_val > sma200_val:
        trend_label = "長線多頭"
    elif not np.isnan(sma200_val) and close_t < ema50_val and ema50_val < sma200_val:
        trend_label = "長線空頭"
    else:
        trend_label = "區間震盪"

    closes_list = close_s.tolist()
    hv_atr = compute_hv_and_atr(high_s.tolist(), low_s.tolist(), closes_list)
    hv20_pct = hv_atr["hv20Pct"]
    candle_meta = evaluate_candle_and_extension(
        float(open_s.iloc[-1]), float(high_s.iloc[-1]), float(low_s.iloc[-1]), close_t, ema50_val
    )
    rs_63d = compute_relative_strength(closes_list, bench_closes) if bench_closes else None

    call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
    put_chains = [(e, d, p) for e, d, _, p in full_chains if not p.empty]

    # 統計總體 Call / Put 成交量、估算資金流，並彙總各行權價 OI 以計 Call Wall / Put Wall / Max Pain
    total_call_vol = 0.0
    total_put_vol = 0.0
    total_call_notional = 0.0
    total_put_notional = 0.0
    call_oi_by_strike: Dict[float, float] = {}
    put_oi_by_strike: Dict[float, float] = {}

    for _, _, cdf in call_chains:
        if {"strike", "volume", "lastPrice"}.issubset(cdf.columns):
            v = _clean_numeric_col(cdf, "volume", default=0.0)
            p = _clean_numeric_col(cdf, "lastPrice", default=0.0)
            v_pos = [float(x) for x in v if math.isfinite(float(x)) and float(x) > 0]
            total_call_vol += sum(v_pos)
            total_call_notional += sum(
                float(vx) * float(px) * 100.0
                for vx, px in zip(v, p)
                if math.isfinite(float(vx)) and math.isfinite(float(px)) and float(vx) > 0 and float(px) > 0
            )
            if "openInterest" in cdf.columns:
                ks = _clean_numeric_col(cdf, "strike", default=0.0)
                ois = _clean_numeric_col(cdf, "openInterest", default=0.0)
                for k_val, oi_val in zip(ks, ois):
                    kf_raw, oif = float(k_val), float(oi_val)
                    if math.isfinite(kf_raw) and math.isfinite(oif) and kf_raw > 0 and oif > 0:
                        kf = round(kf_raw, 2)
                        call_oi_by_strike[kf] = call_oi_by_strike.get(kf, 0.0) + oif
    for _, _, pdf in put_chains:
        if {"strike", "volume", "lastPrice"}.issubset(pdf.columns):
            v = _clean_numeric_col(pdf, "volume", default=0.0)
            p = _clean_numeric_col(pdf, "lastPrice", default=0.0)
            v_pos = [float(x) for x in v if math.isfinite(float(x)) and float(x) > 0]
            total_put_vol += sum(v_pos)
            total_put_notional += sum(
                float(vx) * float(px) * 100.0
                for vx, px in zip(v, p)
                if math.isfinite(float(vx)) and math.isfinite(float(px)) and float(vx) > 0 and float(px) > 0
            )
            if "openInterest" in pdf.columns:
                ks = _clean_numeric_col(pdf, "strike", default=0.0)
                ois = _clean_numeric_col(pdf, "openInterest", default=0.0)
                for k_val, oi_val in zip(ks, ois):
                    kf_raw, oif = float(k_val), float(oi_val)
                    if math.isfinite(kf_raw) and math.isfinite(oif) and kf_raw > 0 and oif > 0:
                        kf = round(kf_raw, 2)
                        put_oi_by_strike[kf] = put_oi_by_strike.get(kf, 0.0) + oif

    walls = compute_options_walls_and_max_pain(call_oi_by_strike, put_oi_by_strike, close_t)
    pc_vol_ratio = round(total_put_vol / total_call_vol, 2) if total_call_vol > 0 else None
    total_flow = total_call_notional + total_put_notional
    call_flow_pct = round((total_call_notional / total_flow) * 100.0, 1) if total_flow > 0 else 50.0
    if call_flow_pct >= 60.0:
        sentiment = "偏多"
    elif call_flow_pct <= 40.0:
        sentiment = "偏空"
    else:
        sentiment = "中性"

    effective_ref = _normalize_us_ref_date(ref_date)
    unusual_calls = _extract_side_unusual_blocks(
        call_chains, close_t, "CALL", limit=3, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )
    unusual_puts = _extract_side_unusual_blocks(
        put_chains, close_t, "PUT", limit=3, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )
    swing_call_obj = _find_swing_itm_call(
        call_chains, close_t, min_dte=21, max_dte=45, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )
    swing_call = (
        {
            "side": "CALL",
            "expiry": swing_call_obj.expiry,
            "dte": swing_call_obj.dte,
            "strike": round(swing_call_obj.strike, 2),
            "lastPrice": round(swing_call_obj.last_price, 2),
            "bid": swing_call_obj.bid,
            "ask": swing_call_obj.ask,
            "spreadPct": swing_call_obj.spread_pct,
            "liquidity": swing_call_obj.liquidity,
            "ivPct": round(swing_call_obj.iv_pct, 1) if _is_finite_positive(swing_call_obj.iv_pct) else None,
            "ivHvRatio": swing_call_obj.iv_hv_ratio,
            "ivVerdictZh": swing_call_obj.iv_verdict_zh,
            "strategyHint": swing_call_obj.strategy_hint,
            "crossesEarnings": swing_call_obj.crosses_earnings,
            "earningsWarning": swing_call_obj.earnings_warning,
            "breakeven": round(swing_call_obj.strike + swing_call_obj.last_price, 2),
        }
        if swing_call_obj is not None
        else None
    )
    swing_put = _find_swing_itm_put(
        put_chains, close_t, min_dte=21, max_dte=45, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )
    small_otm_calls = _extract_small_otm_picks(
        call_chains, close_t, "CALL", limit=2, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )
    small_otm_puts = _extract_small_otm_picks(
        put_chains, close_t, "PUT", limit=2, hv20_pct=hv20_pct, earnings_date=earnings_date, ref_date=effective_ref
    )

    # 以代表合約 IV 計算整體 IV/HV 貴平（嚴格防呆 None / NaN / inf / <= 0）
    rep_iv: Optional[float] = None
    for cand_iv in (
        swing_call.get("ivPct") if swing_call else None,
        swing_put.get("ivPct") if swing_put else None,
        unusual_calls[0].get("ivPct") if unusual_calls else None,
    ):
        if _is_finite_positive(cand_iv):
            rep_iv = round(float(cand_iv), 1)
            break
    safe_hv20 = _sanitize_positive_float(hv20_pct)
    iv_eval = compute_iv_hv_assessment(rep_iv, safe_hv20)
    earn_top = check_earnings_crush_risk(
        swing_call["expiry"] if swing_call else None,
        earnings_date,
        effective_ref,
    )

    # 綜合爆發評分（0–100）
    score = 35
    if is_five_dim:
        score += 25
    elif trend_label == "長線多頭":
        score += 12
    if pct_change >= 3.0:
        score += 12
    elif pct_change >= 1.5:
        score += 7
    elif pct_change > 0:
        score += 3
    if vol_ratio >= 1.5:
        score += 10
    elif vol_ratio >= 1.1:
        score += 5
    if rs_63d is not None and rs_63d >= 8.0:
        score += 5
    if unusual_calls:
        top_c = unusual_calls[0]
        score += 12
        if float(top_c["estNotional"]) >= 1_000_000:
            score += 6
        if float(top_c["volOiRatio"]) >= 3.0:
            score += 5
        if top_c.get("sideBias") == "SELL_LEAN":
            score -= 4
    if any(bool(x.get("strictBurst")) for x in small_otm_calls):
        score += 8
    if call_flow_pct >= 65.0:
        score += 5
    elif call_flow_pct <= 35.0:
        score -= 8
    burst_score = max(10, min(99, int(round(score))))

    return {
        "ticker": ticker.replace("-", "."),
        "yfTicker": ticker,
        "name": name,
        "close": round(close_t, 2),
        "pctChange": round(pct_change, 2),
        "volRatio": round(vol_ratio, 2),
        "trend": trend_label,
        "isFiveDim": is_five_dim,
        "burstScore": burst_score,
        "tvUrl": tv_url,
        "sentiment": sentiment,
        "callFlowPct": call_flow_pct,
        "putCallVolRatio": pc_vol_ratio,
        "totalCallVol": int(round(total_call_vol)),
        "totalPutVol": int(round(total_put_vol)),
        "hv20Pct": hv20_pct,
        "hv60Pct": hv_atr["hv60Pct"],
        "atr14": hv_atr["atr14"],
        "atrPct": hv_atr["atrPct"],
        "stopLoss": hv_atr["stopLoss"],
        "rs63dPct": rs_63d,
        "ema50ExtPct": candle_meta["ema50ExtPct"],
        "isOverextended": candle_meta["isOverextended"],
        "repIvPct": rep_iv,
        "ivHvRatio": iv_eval["ivHvRatio"],
        "ivVerdict": iv_eval["ivVerdict"],
        "ivVerdictZh": iv_eval["ivVerdictZh"],
        "strategyHint": iv_eval["strategyHint"],
        "earningsDate": earn_top["earningsDate"],
        "daysToEarnings": earn_top["daysToEarnings"],
        "callWall": walls["callWall"],
        "callWallOi": walls["callWallOi"],
        "putWall": walls["putWall"],
        "putWallOi": walls["putWallOi"],
        "maxPain": walls["maxPain"],
        "unusualCalls": unusual_calls,
        "unusualPuts": unusual_puts,
        "swingCall": swing_call,
        "swingPut": swing_put,
        "smallOtmCalls": small_otm_calls,
        "smallOtmPuts": small_otm_puts,
    }


def _load_existing_snapshot(filename: str) -> Dict[str, object]:
    """安全讀取先前輸出的 JSON 快照（供歷史訊號追蹤與休市防重推判斷）。"""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base_dir, "docs", "data", filename)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _latest_prices_from_data_map(data_map: Dict[str, pd.DataFrame]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for sym, df in data_map.items():
        if df is not None and not df.empty:
            c = float(df["Close"].iloc[-1])
            if np.isfinite(c) and c > 0:
                out[sym] = c
                out[sym.replace("-", ".")] = c
                if sym.endswith(".HK"):
                    out[sym.replace(".HK", "")] = c
    return out


def _extract_trading_dates_from_data_map(data_map: Optional[Dict[str, pd.DataFrame]]) -> List[date]:
    if not data_map:
        return []
    dates_set: Set[date] = set()
    bench = data_map.get("2800.HK")
    dfs = [bench] if (bench is not None and not bench.empty) else list(data_map.values())[:10]
    for df in dfs:
        if df is None or df.empty:
            continue
        for idx in df.index:
            try:
                dates_set.add(pd.Timestamp(idx).date())
            except Exception:
                continue
    return sorted(dates_set)


def export_hk_dashboard_snapshot(
    trade_date: str,
    scanned_count: int,
    candidates: List[StockCandidate],
    market_regime: Dict[str, object],
    backtest_summary: Dict[str, object],
    data_map: Dict[str, pd.DataFrame],
    min_avg_turnover_20d: Optional[float] = None,
    output_dir: Optional[str] = None,
    bear_candidates: Optional[List[HKBearCandidate]] = None,
    bear_backtest: Optional[Dict[str, object]] = None,
    extra_universe_path: Optional[str] = None,
    extra_universe_status: Optional[Dict[str, object]] = None,
    smallcap_min_turnover_hkd: Optional[float] = None,
) -> Dict[str, object]:
    """輸出港股五維突破與歷史戰績靜態數據檔（docs/data/hk_breakouts_data.json & .js）。"""
    prev = _load_existing_snapshot("hk_breakouts_data.json")
    latest_prices = _latest_prices_from_data_map(data_map)
    threshold = float(min_avg_turnover_20d) if (min_avg_turnover_20d is not None and min_avg_turnover_20d > 0) else None
    smallcap_floor = (
        float(smallcap_min_turnover_hkd)
        if (smallcap_min_turnover_hkd is not None and math.isfinite(float(smallcap_min_turnover_hkd)) and float(smallcap_min_turnover_hkd) > 0)
        else None
    )
    extra_meta_map = _load_local_hk_extra_metadata(extra_universe_path) if extra_universe_path is not None else {}

    if extra_universe_status is None:
        trading_dates = _extract_trading_dates_from_data_map(data_map)
        extra_universe_status = evaluate_hk_extra_universe_freshness(
            extra_universe_path=extra_universe_path,
            latest_trade_date=trade_date,
            trading_dates=trading_dates,
        )

    exported_candidates: List[Dict[str, object]] = []
    filtered_candidates: List[StockCandidate] = []
    for s in candidates:
        cand_ticker = (
            _normalize_hk_ticker(s.ticker)
            or _normalize_hk_ticker(s.display_code)
            or f"{s.display_code}.HK"
        )
        disp_code = cand_ticker[:-3] if cand_ticker.endswith(".HK") else s.display_code
        df = data_map.get(s.ticker)
        if df is None:
            df = data_map.get(cand_ticker)

        avg_turnover_20d = s.avg_turnover_20d
        turnover_today = s.turnover_today
        liquidity_tier = s.liquidity_tier
        liquidity_label_zh = s.liquidity_label_zh
        passes_liquidity = s.passes_liquidity

        if avg_turnover_20d is None and df is not None:
            liq = compute_hk_liquidity_metrics(df, min_avg_turnover_20d=threshold)
            avg_turnover_20d = liq["avgTurnover20d"]
            turnover_today = liq["turnoverToday"]
            liquidity_tier = liq["liquidityTier"]
            liquidity_label_zh = liq["liquidityLabelZh"]
            passes_liquidity = bool(liq["passesLiquidity"])
        elif threshold is not None:
            passes_liquidity = (
                avg_turnover_20d is not None
                and isinstance(avg_turnover_20d, (int, float))
                and math.isfinite(avg_turnover_20d)
                and avg_turnover_20d >= threshold
            )

        if threshold is not None and not passes_liquidity:
            continue

        is_smallcap = bool(s.from_extra_pool or (cand_ticker not in HK_MAJOR_STOCKS and cand_ticker in extra_meta_map))
        if smallcap_floor is not None:
            sc_pass, _ = passes_hk_smallcap_liquidity_filter(
                avg_turnover_20d=avg_turnover_20d if isinstance(avg_turnover_20d, (int, float)) else None,
                turnover_today=turnover_today if isinstance(turnover_today, (int, float)) else None,
                is_smallcap=is_smallcap,
                min_turnover_hkd=smallcap_floor,
            )
            if not sc_pass:
                continue

        base_score = (
            s.base_score
            if s.base_score is not None
            else compute_hk_five_dim_base_score(s.vol_ratio, s.close_pos, s.rs_63d_pct, s.is_overextended)
        )
        stock_extra_meta = extra_meta_map.get(cand_ticker)
        has_inline_chip_data = any(
            v is not None
            for v in (
                s.ccass_top5_pct,
                s.ccass_top10_pct,
                s.ccass_top5_delta_5d,
                s.corp_action_status,
                s.sdi_status,
            )
        ) or bool(s.chip_corp_tags)
        if has_inline_chip_data:
            chip_eval = evaluate_hk_chip_and_corp_signals(
                {
                    "ccassTop5Pct": s.ccass_top5_pct,
                    "ccassTop10Pct": s.ccass_top10_pct,
                    "ccassTop5Delta5d": s.ccass_top5_delta_5d,
                    "corpActionStatus": s.corp_action_status,
                    "corpActionSummary": s.corp_action_summary,
                    "sdiStatus": s.sdi_status,
                    "sdiSummary": s.sdi_summary,
                },
                base_score=base_score,
            )
            if s.chip_corp_tags:
                chip_eval["chipCorpTags"] = list(s.chip_corp_tags)
            if s.composite_score is not None:
                chip_eval["compositeScore"] = s.composite_score
            if s.chip_corp_score_delta:
                chip_eval["chipCorpScoreDelta"] = s.chip_corp_score_delta
        else:
            chip_eval = evaluate_hk_chip_and_corp_signals(stock_extra_meta, base_score=base_score)

        filtered_candidates.append(s)
        stop_loss_pct = _compute_hk_stop_loss_pct(s.close, s.stop_loss, direction="LONG")
        safe_stop_loss = _safe_hk_round(s.stop_loss, 2) if stop_loss_pct is not None else None
        exported_candidates.append(
            {
                "ticker": cand_ticker,
                "displayCode": disp_code,
                "name": s.name,
                "close": _safe_hk_round(s.close, 2),
                "pctChange": _safe_hk_round(s.pct_change, 2),
                "volRatio": _safe_hk_round(s.vol_ratio, 2),
                "closePos": _safe_hk_round(s.close_pos, 2),
                "ema50ExtPct": _safe_hk_round(s.ema50_ext_pct, 2),
                "isOverextended": bool(s.is_overextended),
                "atr14": _safe_hk_round(s.atr14, 2),
                "stopLoss": safe_stop_loss,
                "stopLossPct": stop_loss_pct,
                "hv20Pct": _safe_hk_round(s.hv20_pct, 1),
                "rs63dPct": _safe_hk_round(s.rs_63d_pct, 2),
                "avgTurnover20d": _safe_hk_round(avg_turnover_20d, 2),
                "turnoverToday": _safe_hk_round(turnover_today, 2),
                "liquidityTier": liquidity_tier,
                "liquidityLabelZh": liquidity_label_zh,
                "passesLiquidity": passes_liquidity,
                "baseScore": base_score,
                "chipCorpScoreDelta": chip_eval["chipCorpScoreDelta"],
                "compositeScore": chip_eval["compositeScore"],
                "ccassTop5Pct": chip_eval["ccassTop5Pct"],
                "ccassTop10Pct": chip_eval["ccassTop10Pct"],
                "ccassTop5Delta5d": chip_eval["ccassTop5Delta5d"],
                "corpActionStatus": chip_eval["corpActionStatus"],
                "corpActionSummary": chip_eval["corpActionSummary"],
                "sdiStatus": chip_eval["sdiStatus"],
                "sdiSummary": chip_eval["sdiSummary"],
                "chipCorpTags": chip_eval["chipCorpTags"],
                "tvUrl": s.tv_url,
                "hkexNewsUrl": build_hkex_news_url(cand_ticker),
                "hkexQuoteUrl": build_hkex_quote_url(cand_ticker),
                "hkOptionGuide": asdict(s.hk_option_guide) if s.hk_option_guide else None,
            }
        )

    new_hist_entries: List[Dict[str, object]] = []
    for s in filtered_candidates:
        if not (isinstance(s.close, (int, float)) and not isinstance(s.close, bool) and math.isfinite(s.close) and s.close > 0):
            continue
        vol_ok = isinstance(s.vol_ratio, (int, float)) and not isinstance(s.vol_ratio, bool) and math.isfinite(s.vol_ratio)
        rs_ok = isinstance(s.rs_63d_pct, (int, float)) and not isinstance(s.rs_63d_pct, bool) and math.isfinite(s.rs_63d_pct)
        detail_parts: List[str] = []
        if vol_ok:
            detail_parts.append(f"量比 {float(s.vol_ratio):.2f}x")
        if rs_ok:
            detail_parts.append(f"RS {float(s.rs_63d_pct):+.1f}%")
        new_hist_entries.append(
            {
                "ticker": _normalize_hk_ticker(s.ticker) or _normalize_hk_ticker(s.display_code) or f"{s.display_code}.HK",
                "name": s.name,
                "source": "港股五維共振",
                "entryClose": _safe_hk_round(s.close, 2),
                "detail": "｜".join(detail_parts) if detail_parts else "五維共振",
                "tvUrl": s.tv_url,
            }
        )
    signal_history = update_signal_history(
        existing_history=prev.get("signalHistory") if isinstance(prev.get("signalHistory"), list) else [],
        trade_date=trade_date,
        new_entries=new_hist_entries,
        latest_prices=latest_prices,
        max_dates=15,
    )

    exported_bear_candidates: List[Dict[str, object]] = []
    for b in (bear_candidates or []):
        b_ticker = (
            _normalize_hk_ticker(b.ticker)
            or _normalize_hk_ticker(b.display_code)
            or f"{b.display_code}.HK"
        )
        b_disp = b_ticker[:-3] if b_ticker.endswith(".HK") else b.display_code
        b_sl_pct = _compute_hk_stop_loss_pct(b.close, b.stop_loss, direction="SHORT")
        b_safe_sl = _safe_hk_round(b.stop_loss, 2) if b_sl_pct is not None else None
        exported_bear_candidates.append(
            {
                "ticker": b_ticker,
                "displayCode": b_disp,
                "name": b.name,
                "close": _safe_hk_round(b.close, 2),
                "pctChange": _safe_hk_round(b.pct_change, 2),
                "volRatio": _safe_hk_round(b.vol_ratio, 2),
                "closePos": _safe_hk_round(b.close_pos, 2),
                "avgTurnover20dM": _safe_hk_round(b.avg_turnover_20d_m, 2),
                "atr14": _safe_hk_round(b.atr14, 2),
                "stopLoss": b_safe_sl,
                "stopLossPct": b_sl_pct,
                "tvUrl": b.tv_url,
                "hkexNewsUrl": build_hkex_news_url(b_ticker),
                "hkexQuoteUrl": build_hkex_quote_url(b_ticker),
            }
        )

    payload: Dict[str, object] = _sanitize_json_payload(
        {
            "meta": {
                "market": "HK",
                "tradeDate": trade_date,
                "generatedAtHKT": datetime.now(HKT).strftime("%Y-%m-%d %H:%M HKT"),
                "scannedCount": scanned_count,
                "hitCount": len(exported_candidates),
                "bearHitCount": len(exported_bear_candidates),
                "minAvgTurnover20d": threshold,
                "smallcapMinTurnoverHkd": smallcap_floor,
                "extraUniverseDate": extra_universe_status.get("sourceScanDate") if isinstance(extra_universe_status, dict) else None,
                "extraUniverseStale": bool(extra_universe_status.get("isStale")) if isinstance(extra_universe_status, dict) else False,
            },
            "extraUniverseStatus": extra_universe_status,
            "marketRegime": market_regime,
            "backtest": backtest_summary,
            "bearBacktest": bear_backtest,
            "candidates": exported_candidates,
            "bearCandidates": exported_bear_candidates,
            "signalHistory": signal_history,
        }
    )

    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = output_dir if output_dir is not None else os.path.join(base_dir, "docs", "data")
    os.makedirs(data_dir, exist_ok=True)
    json_path = os.path.join(data_dir, "hk_breakouts_data.json")
    js_path = os.path.join(data_dir, "hk_breakouts_data.js")
    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with open(json_path, "w", encoding="utf-8") as f:
        f.write(json_str)
    with open(js_path, "w", encoding="utf-8") as f:
        f.write("window.__HK_BREAKOUTS_DATA__ = ")
        f.write(json_str)
        f.write(";\n")
    logger.info("已輸出港股五維戰情室數據：%s（命中 %d 隻，歷史追蹤 %d 筆）", json_path, len(exported_candidates), len(signal_history))
    return payload


US_SIGNAL_HISTORY_MAX_DATES: int = 30
US_SIGNAL_HISTORY_MAX_DATES_CAP: int = 90


def _resolve_us_signal_history_max_dates(override: Optional[int] = None) -> int:
    """Resolve rolling trade-date retention limit for US signalHistory (default 30, capped [1, 90])."""
    raw = override
    if raw is None:
        env_raw = os.getenv("US_SIGNAL_HISTORY_MAX_DATES", "").strip()
        if env_raw:
            try:
                raw = int(env_raw)
            except ValueError:
                raw = US_SIGNAL_HISTORY_MAX_DATES
        else:
            raw = US_SIGNAL_HISTORY_MAX_DATES
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = US_SIGNAL_HISTORY_MAX_DATES
    return max(1, min(US_SIGNAL_HISTORY_MAX_DATES_CAP, val))


def _extract_us_signal_context(
    ticker: str,
    contract_iv_hv: object,
    ticker_profiles: Dict[str, Dict[str, object]],
) -> Tuple[Optional[float], Optional[float]]:
    """Safely extract (ivHvRatio, callFlowPct) for a signalHistory entry without fabricating values."""
    prof = ticker_profiles.get(ticker) or ticker_profiles.get(ticker.replace(".", "-")) or {}
    iv_hv: Optional[float] = None
    for cand in (contract_iv_hv, prof.get("ivHvRatio") if isinstance(prof, dict) else None):
        if _is_finite_positive(cand):
            iv_hv = round(float(cand), 2)
            break

    call_flow: Optional[float] = None
    raw_cf = prof.get("callFlowPct") if isinstance(prof, dict) else None
    if _is_finite_nonneg(raw_cf) and float(raw_cf) <= 100.0:
        call_flow = round(float(raw_cf), 1)
    return iv_hv, call_flow


def export_us_dashboard_snapshot(
    trade_date: str,
    scanned_count: int,
    prefiltered_count: int,
    part1_candidates: List[StockCandidate],
    radar2_items: List[UnusualCallRadarItem],
    radar3_items: List[UnusualCallRadarItem],
    ticker_profiles: Dict[str, Dict[str, object]],
    market_regime: Optional[Dict[str, object]] = None,
    backtest_summary: Optional[Dict[str, object]] = None,
    data_map: Optional[Dict[str, pd.DataFrame]] = None,
    output_dir: Optional[str] = None,
    max_history_dates: Optional[int] = None,
) -> Dict[str, object]:
    """輸出美股戰情室靜態網站數據檔（含大市燈號、2 年回測與近 N 日訊號追蹤）。"""
    prev = _load_existing_snapshot("us_options_data.json")
    latest_prices = _latest_prices_from_data_map(data_map or {})
    for sym, prof in ticker_profiles.items():
        if _is_finite_positive(prof.get("close")):
            latest_prices[sym] = float(prof["close"])

    # 先整理 Put 機構大單異動榜（Top 10），同步供網站切頁與 signalHistory 持久化追蹤
    put_blocks_board: List[Dict[str, object]] = []
    for prof in ticker_profiles.values():
        if not isinstance(prof, dict):
            continue
        u_puts = prof.get("unusualPuts") or []
        if not isinstance(u_puts, list) or not u_puts:
            continue
        top_p = u_puts[0]
        if not isinstance(top_p, dict):
            continue
        put_blocks_board.append(
            {
                "ticker": prof.get("ticker"),
                "name": prof.get("name"),
                "close": prof.get("close"),
                "pctChange": prof.get("pctChange"),
                "burstScore": prof.get("burstScore"),
                "tvUrl": prof.get("tvUrl"),
                "contract": top_p,
            }
        )
    put_blocks_board.sort(
        key=lambda x: (
            float(x["contract"].get("estNotional"))
            if isinstance(x.get("contract"), dict) and _is_finite_nonneg(x["contract"].get("estNotional"))
            else -1.0
        ),
        reverse=True,
    )
    put_radar_top = put_blocks_board[:10]

    new_hist_entries: List[Dict[str, object]] = []
    for s in part1_candidates:
        if not _is_finite_positive(s.close):
            continue
        c_iv_hv = (
            s.unusual_call.iv_hv_ratio
            if s.unusual_call is not None
            else (s.swing_call.iv_hv_ratio if s.swing_call is not None else None)
        )
        iv_hv_val, call_flow_val = _extract_us_signal_context(s.display_code, c_iv_hv, ticker_profiles)
        vol_str = f"{s.vol_ratio:.2f}x" if _is_finite_nonneg(s.vol_ratio) else "N/A"
        pct_str = (
            f"{float(s.pct_change):+.1f}%"
            if (not isinstance(s.pct_change, bool) and isinstance(s.pct_change, (int, float)) and math.isfinite(float(s.pct_change)))
            else "N/A"
        )
        new_hist_entries.append(
            {
                "ticker": s.display_code,
                "name": s.name,
                "source": "雷達一·五維共振",
                "direction": "LONG",
                "side": "CALL",
                "entryClose": round(float(s.close), 2),
                "ivHvRatio": iv_hv_val,
                "callFlowPct": call_flow_val,
                "detail": f"量比 {vol_str}｜漲 {pct_str}",
                "tvUrl": s.tv_url,
            }
        )
    for item in radar2_items:
        if not _is_finite_positive(item.close):
            continue
        c = item.contract
        iv_hv_val, call_flow_val = _extract_us_signal_context(
            item.display_code, getattr(c, "iv_hv_ratio", None), ticker_profiles
        )
        vol_oi_str = f"{c.vol_oi_ratio:.1f}x" if _is_finite_nonneg(getattr(c, "vol_oi_ratio", None)) else "N/A"
        new_hist_entries.append(
            {
                "ticker": item.display_code,
                "name": item.name,
                "source": "雷達二·機構大單",
                "direction": "LONG",
                "side": "CALL",
                "entryClose": round(float(item.close), 2),
                "ivHvRatio": iv_hv_val,
                "callFlowPct": call_flow_val,
                "detail": f"{c.expiry} {_format_strike(c.strike)}C ({vol_oi_str})",
                "tvUrl": item.tv_url,
            }
        )
    for item in radar3_items:
        if not _is_finite_positive(item.close):
            continue
        c = item.contract
        iv_hv_val, call_flow_val = _extract_us_signal_context(
            item.display_code, getattr(c, "iv_hv_ratio", None), ticker_profiles
        )
        px_str = f"${c.last_price:.2f}" if _is_finite_positive(getattr(c, "last_price", None)) else "N/A"
        new_hist_entries.append(
            {
                "ticker": item.display_code,
                "name": item.name,
                "source": "雷達三·小資OTM",
                "direction": "LONG",
                "side": "CALL",
                "entryClose": round(float(item.close), 2),
                "ivHvRatio": iv_hv_val,
                "callFlowPct": call_flow_val,
                "detail": f"{c.expiry} {_format_strike(c.strike)}C ({px_str})",
                "tvUrl": item.tv_url,
            }
        )
    for p_item in put_radar_top:
        p_ticker = str(p_item.get("ticker") or "").strip()
        p_close = p_item.get("close")
        p_contract = p_item.get("contract")
        if not p_ticker or not _is_finite_positive(p_close) or not isinstance(p_contract, dict):
            continue
        iv_hv_val, call_flow_val = _extract_us_signal_context(
            p_ticker, p_contract.get("ivHvRatio"), ticker_profiles
        )
        p_exp = str(p_contract.get("expiry") or "").strip()
        p_strike_raw = p_contract.get("strike")
        p_strike_str = _format_strike(float(p_strike_raw)) if _is_finite_positive(p_strike_raw) else "$--"
        p_vol_oi = p_contract.get("volOiRatio")
        p_vol_oi_str = f"{float(p_vol_oi):.1f}x" if _is_finite_nonneg(p_vol_oi) else "N/A"
        new_hist_entries.append(
            {
                "ticker": p_ticker,
                "name": str(p_item.get("name") or p_ticker),
                "source": "看跌異動雷達",
                "direction": "SHORT",
                "side": "PUT",
                "entryClose": round(float(p_close), 2),
                "ivHvRatio": iv_hv_val,
                "callFlowPct": call_flow_val,
                "detail": f"{p_exp} {p_strike_str}P ({p_vol_oi_str})".strip(),
                "tvUrl": str(p_item.get("tvUrl") or ""),
            }
        )

    resolved_max_dates = _resolve_us_signal_history_max_dates(max_history_dates)
    signal_history = update_signal_history(
        existing_history=prev.get("signalHistory") if isinstance(prev.get("signalHistory"), list) else [],
        trade_date=trade_date,
        new_entries=new_hist_entries,
        latest_prices=latest_prices,
        max_dates=resolved_max_dates,
    )

    payload = {
        "meta": {
            "market": "US",
            "tradeDate": trade_date,
            "generatedAtHKT": datetime.now(HKT).strftime("%Y-%m-%d %H:%M HKT"),
            "scannedCount": scanned_count,
            "activePrefilteredCount": prefiltered_count,
            "analyzedTickerCount": len(ticker_profiles),
            "signalHistoryMaxDates": resolved_max_dates,
        },
        "marketRegime": market_regime,
        "backtest": backtest_summary,
        "signalHistory": signal_history,
        "radar1": [
            {
                "ticker": s.display_code,
                "name": s.name,
                "close": round(s.close, 2),
                "pctChange": round(s.pct_change, 2),
                "volRatio": round(s.vol_ratio, 2),
                "closePos": s.close_pos,
                "ema50ExtPct": s.ema50_ext_pct,
                "isOverextended": s.is_overextended,
                "atr14": s.atr14,
                "stopLoss": s.stop_loss,
                "rs63dPct": s.rs_63d_pct,
                "earningsDate": s.earnings_date,
                "daysToEarnings": s.days_to_earnings,
                "tvUrl": s.tv_url,
                "burstScore": ticker_profiles.get(s.display_code, {}).get("burstScore", 80),
                "unusualCall": asdict(s.unusual_call) if s.unusual_call else None,
                "swingCall": asdict(s.swing_call) if s.swing_call else None,
            }
            for s in part1_candidates
        ],
        "radar2": [
            {
                "ticker": item.display_code,
                "name": item.name,
                "close": round(item.close, 2),
                "pctChange": round(item.pct_change, 2),
                "volRatio": round(item.vol_ratio, 2),
                "tvUrl": item.tv_url,
                "burstScore": ticker_profiles.get(item.display_code, {}).get("burstScore", 75),
                "contract": asdict(item.contract),
            }
            for item in radar2_items
        ],
        "radar3": [
            {
                "ticker": item.display_code,
                "name": item.name,
                "close": round(item.close, 2),
                "pctChange": round(item.pct_change, 2),
                "volRatio": round(item.vol_ratio, 2),
                "tvUrl": item.tv_url,
                "burstScore": ticker_profiles.get(item.display_code, {}).get("burstScore", 82),
                "contract": asdict(item.contract),
            }
            for item in radar3_items
        ],
        "putRadar": put_radar_top,
        "tickers": ticker_profiles,
    }

    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = output_dir if output_dir is not None else os.path.join(base_dir, "docs", "data")
    os.makedirs(data_dir, exist_ok=True)

    json_path = os.path.join(data_dir, "us_options_data.json")
    js_path = os.path.join(data_dir, "us_options_data.js")

    clean_payload = _sanitize_json_payload(payload)
    json_str = json.dumps(clean_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with open(json_path, "w", encoding="utf-8") as f:
        f.write(json_str)
    with open(js_path, "w", encoding="utf-8") as f:
        f.write("window.__OPTIONS_DASHBOARD_DATA__ = ")
        f.write(json_str)
        f.write(";\n")

    logger.info(
        "已輸出期權戰情室網站數據：%s（收錄 %d 隻美股完整 Call/Put 剖析，歷史追蹤 %d 筆）",
        json_path,
        len(ticker_profiles),
        len(signal_history),
    )
    return clean_payload  # type: ignore[return-value]


def enrich_us_breakout_options(
    candidates: List[StockCandidate],
    ref_date: date,
) -> Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]]:
    """
    為第一部分（五維量價共振）美股中選股補充財報日、7–60 天 Call 大單資訊及 21–45 天微價內波段 Call 建議。
    同時回傳已抓取的 Call+Put 完整期權鏈字典供雷達三與戰情室網站複用，避免重複請求 Yahoo Finance。
    """
    fetched_chains: Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]] = {}
    if not candidates:
        return fetched_chains

    effective_ref = _normalize_us_ref_date(ref_date)
    logger.info("正在為 %d 隻五維共振美股抓取財報日與 7–60 天 Call/Put 期權鏈...", len(candidates))
    for idx, stock in enumerate(candidates):
        if idx > 0:
            time.sleep(random.uniform(0.15, 0.30))
        earn_dt = _fetch_next_earnings_date(stock.ticker, effective_ref)
        if earn_dt:
            earn_meta = check_earnings_crush_risk(None, earn_dt, effective_ref)
            stock.earnings_date = earn_meta["earningsDate"]
            stock.days_to_earnings = earn_meta["daysToEarnings"]
        full_chains = _fetch_option_chains_in_window(stock.ticker, effective_ref, min_dte=7, max_dte=60)
        if not full_chains:
            continue
        fetched_chains[stock.ticker] = full_chains
        call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
        stock.unusual_call = _find_top_unusual_call(
            call_chains,
            spot_price=stock.close,
            hv20_pct=stock.hv20_pct,
            earnings_date=stock.earnings_date,
            ref_date=ref_date,
        )
        stock.swing_call = _find_swing_itm_call(
            call_chains,
            stock.close,
            min_dte=21,
            max_dte=45,
            hv20_pct=stock.hv20_pct,
            earnings_date=stock.earnings_date,
            ref_date=ref_date,
        )

    return fetched_chains


def run_us_unusual_call_radar(
    data_map: Dict[str, pd.DataFrame],
    universe: Dict[str, Tuple[str, str]],
    exclude_tickers: set[str],
    latest_date: Optional[pd.Timestamp],
    ref_date: date,
    part1_candidates: Optional[List[StockCandidate]] = None,
    part1_chains: Optional[Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]]] = None,
    bench_closes: Optional[List[float]] = None,
) -> Tuple[List[UnusualCallRadarItem], List[UnusualCallRadarItem], int, int, Dict[str, Dict[str, object]]]:
    """
    同時驅動美股雷達二、雷達三與戰情室網站 Call/Put 個股資料庫（單次抓取期權鏈、零額外請求）：
    - 活躍股排序改為「正股成交額加權活躍度」，確保高流動性龍頭優先掃描、唔會俾冷門細股搶晒時間預算。
    - 為所有上榜標的與核心熱門股補充下一次財報日並標註 IV Crush 防雷警示。
    """
    active_stocks: List[Tuple[float, str, float, float, float, bool]] = []
    active_set: set[str] = set()

    for ticker, df in data_map.items():
        if ticker in exclude_tickers:
            continue
        if len(df) < 21:
            continue
        if latest_date is not None and pd.Timestamp(df.index[-1]).normalize() < latest_date:
            continue

        close_t = float(df["Close"].iloc[-1])
        open_t = float(df["Open"].iloc[-1])
        close_prev = float(df["Close"].iloc[-2])
        vol_t = float(df["Volume"].iloc[-1])
        prev_20_vol_avg = float(df["Volume"].iloc[-21:-1].mean())

        if (
            close_prev <= 0
            or prev_20_vol_avg <= 0
            or vol_t <= 0
            or any(np.isnan(v) or np.isinf(v) for v in (close_t, open_t, close_prev, vol_t, prev_20_vol_avg))
        ):
            continue

        pct_change = ((close_t - close_prev) / close_prev) * 100.0
        vol_ratio = vol_t / prev_20_vol_avg

        # 前置初篩：漲幅 >= 1.5% 或（量比 >= 1.1 倍且當日收陽燭）
        if (pct_change >= 1.5) or (vol_ratio >= 1.1 and close_t > open_t):
            dollar_vol = close_t * vol_t
            liq_bonus = math.log10(max(dollar_vol, 1.0)) * 1.2
            activity_score = max(pct_change, 0.0) + max(vol_ratio - 1.0, 0.0) * 4.0 + liq_bonus
            active_stocks.append((activity_score, ticker, close_t, pct_change, vol_ratio, True))
            active_set.add(ticker)

    core_set = set(US_CORE_DASHBOARD_TICKERS)
    active_stocks.sort(key=lambda item: (1 if item[1] in core_set else 0, item[0]), reverse=True)
    prefiltered_count = len(active_stocks)

    # 補充核心必收熱門股／ETF（僅供網站即時查股使用，優先排隊確保熱門標的穩定收錄）
    extra_core_items: List[Tuple[float, str, float, float, float, bool]] = []
    missing_etfs = [t for t in US_CORE_DASHBOARD_TICKERS if t not in data_map]
    if missing_etfs:
        etf_data = download_market_data(missing_etfs, batch_size=20, delay=0.4, max_retries=2)
        data_map.update(etf_data)

    for core_t in US_CORE_DASHBOARD_TICKERS:
        if core_t in exclude_tickers or core_t in active_set:
            continue
        df = data_map.get(core_t)
        if df is None or len(df) < 21:
            continue
        close_t = float(df["Close"].iloc[-1])
        close_prev = float(df["Close"].iloc[-2])
        vol_t = float(df["Volume"].iloc[-1])
        prev_20_vol_avg = float(df["Volume"].iloc[-21:-1].mean())
        if (
            close_t <= 0
            or close_prev <= 0
            or vol_t < 0
            or prev_20_vol_avg <= 0
            or any(not math.isfinite(v) for v in (close_t, close_prev, vol_t, prev_20_vol_avg))
        ):
            continue
        pct_change = ((close_t - close_prev) / close_prev) * 100.0
        vol_ratio = vol_t / prev_20_vol_avg
        extra_core_items.append((-1.0, core_t, close_t, pct_change, vol_ratio, False))

    scan_queue = extra_core_items + active_stocks
    logger.info(
        "【雷達二／三】前置初篩完成：%d 隻活躍美股（另附 %d 隻核心熱門股供網站查詢），開始深度掃描 7–45 天 Call/Put 期權鏈...",
        prefiltered_count,
        len(extra_core_items),
    )

    radar_start = time.monotonic()
    radar2_raw: List[Tuple[str, float, float, float, UnusualCallContract]] = []
    radar3_raw: List[Tuple[str, float, float, float, UnusualCallContract]] = []
    ticker_profiles: Dict[str, Dict[str, object]] = {}
    scanned_count = 0

    # 先處理雷達一已抓好的期權鏈（零額外網路請求）
    if part1_candidates and part1_chains:
        for stock in part1_candidates:
            full_chains = part1_chains.get(stock.ticker)
            if not full_chains:
                continue
            call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
            small_otm = _find_top_small_otm_call(
                call_chains,
                spot_price=stock.close,
                hv20_pct=stock.hv20_pct,
                earnings_date=stock.earnings_date,
                ref_date=ref_date,
            )
            if small_otm is not None:
                radar3_raw.append((stock.ticker, stock.close, stock.pct_change, stock.vol_ratio, small_otm))
            df = data_map.get(stock.ticker)
            if df is not None:
                prof = _build_ticker_dashboard_profile(
                    stock.ticker,
                    stock.name,
                    stock.tv_url,
                    df,
                    full_chains,
                    is_five_dim=True,
                    bench_closes=bench_closes,
                    earnings_date=stock.earnings_date,
                    ref_date=ref_date,
                )
                if prof:
                    ticker_profiles[str(prof["ticker"])] = prof

    def _scan_one(
        item: Tuple[float, str, float, float, float, bool],
    ) -> Optional[
        Tuple[
            str,
            float,
            float,
            float,
            bool,
            Optional[UnusualCallContract],
            Optional[UnusualCallContract],
            Optional[Dict[str, object]],
        ]
    ]:
        _, ticker, close_t, pct_change, vol_ratio, is_radar_eligible = item
        if time.monotonic() - radar_start > US_RADAR_TIME_BUDGET_SEC:
            return None
        time.sleep(random.uniform(0.04, 0.12))
        full_chains = _fetch_option_chains_in_window(ticker, ref_date, min_dte=7, max_dte=45)
        if not full_chains:
            return None

        df = data_map.get(ticker)
        hv20_pct = None
        if df is not None and len(df) >= 21:
            hv20_pct = compute_hv_and_atr(
                df["High"].astype(float).tolist(),
                df["Low"].astype(float).tolist(),
                df["Close"].astype(float).tolist(),
            )["hv20Pct"]

        # 核心熱門股順手附帶財報日檢查（ETF 如 SPY/QQQ/IWM 跳過）
        earn_dt = None
        if ticker in core_set and ticker not in ("SPY", "QQQ", "IWM"):
            earn_dt = _fetch_next_earnings_date(ticker, ref_date)

        call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
        top_big = (
            _find_top_unusual_call(call_chains, spot_price=close_t, hv20_pct=hv20_pct, earnings_date=earn_dt, ref_date=ref_date)
            if is_radar_eligible
            else None
        )
        top_small_otm = (
            _find_top_small_otm_call(call_chains, spot_price=close_t, hv20_pct=hv20_pct, earnings_date=earn_dt, ref_date=ref_date)
            if is_radar_eligible
            else None
        )

        fallback_name, exchange_hint = universe.get(
            ticker, US_CORE_TICKER_NAMES.get(ticker, (ticker, ""))
        )
        tv_url = build_tradingview_url(ticker, "US", exchange_hint)
        profile = (
            _build_ticker_dashboard_profile(
                ticker,
                fallback_name,
                tv_url,
                df,
                full_chains,
                is_five_dim=False,
                bench_closes=bench_closes,
                earnings_date=earn_dt,
                ref_date=ref_date,
            )
            if df is not None
            else None
        )
        return ticker, close_t, pct_change, vol_ratio, is_radar_eligible, top_big, top_small_otm, profile

    if scan_queue:
        with ThreadPoolExecutor(max_workers=US_RADAR_MAX_WORKERS) as executor:
            futures = [executor.submit(_scan_one, item) for item in scan_queue]
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    scanned_count += 1
                    if res is not None:
                        ticker, close_t, pct_change, vol_ratio, _, top_big, top_small_otm, profile = res
                        if top_big is not None:
                            radar2_raw.append((ticker, close_t, pct_change, vol_ratio, top_big))
                        if top_small_otm is not None:
                            radar3_raw.append((ticker, close_t, pct_change, vol_ratio, top_small_otm))
                        if profile is not None:
                            ticker_profiles[str(profile["ticker"])] = profile
                except Exception as exc:
                    logger.debug("期權雷達掃描單股時發生非致命錯誤：%s", exc)

    radar_elapsed = time.monotonic() - radar_start

    # 雷達二：優先緊密/正常兩邊報價，其次無價差後備，最後寬價差，再按估算成交總金額由高至低取 Top 5
    def _contract_liq_rank(c: UnusualCallContract) -> int:
        if c.spread_pct is not None and _is_finite_nonneg(c.spread_pct):
            return 2 if float(c.spread_pct) <= US_OPT_PREFERRED_SPREAD_PCT else 0
        return 1 if c.liquidity != "WIDE" else 0

    radar2_raw.sort(
        key=lambda item: (_contract_liq_rank(item[4]), item[4].est_notional),
        reverse=True,
    )
    radar2_top_raw = radar2_raw[:US_RADAR_TOP_N]

    # 雷達三：優先流動性，再按成交量（Volume 張數）由高至低取 Top 5（同張數則比成交額）
    radar3_raw.sort(
        key=lambda item: (_contract_liq_rank(item[4]), item[4].volume, item[4].est_notional),
        reverse=True,
    )
    radar3_top_raw = radar3_raw[:US_RADAR_TOP_N]

    logger.info(
        "【雷達二／三】深度期權掃描完成：耗時 %.1f 秒｜雷達二檢出 %d 隻（取前 %d）｜雷達三檢出 %d 隻（取前 %d）｜網站收錄 %d 隻。",
        radar_elapsed,
        len(radar2_raw),
        len(radar2_top_raw),
        len(radar3_raw),
        len(radar3_top_raw),
        len(ticker_profiles),
    )

    # 針對最終上榜標的補齊公司名稱、TradingView 交易所前綴與下一次財報日（同步回寫至合約與戰情室）
    meta_cache: Dict[str, Tuple[str, str]] = {}
    earn_cache: Dict[str, Optional[str]] = {}

    def _to_radar_items(
        raw_list: List[Tuple[str, float, float, float, UnusualCallContract]],
    ) -> List[UnusualCallRadarItem]:
        items: List[UnusualCallRadarItem] = []
        for ticker, close_t, pct_change, vol_ratio, contract in raw_list:
            if ticker not in meta_cache:
                fallback_name, exchange_hint = universe.get(ticker, (ticker, ""))
                meta_cache[ticker] = enrich_candidate_metadata(ticker, "US", fallback_name, exchange_hint)
            if ticker not in earn_cache:
                disp_k = ticker.replace("-", ".")
                existing_ed = ticker_profiles.get(disp_k, {}).get("earningsDate")
                earn_cache[ticker] = str(existing_ed) if existing_ed else _fetch_next_earnings_date(ticker, ref_date)

            earn_dt = earn_cache[ticker]
            if earn_dt:
                ec = check_earnings_crush_risk(contract.expiry, earn_dt, ref_date)
                contract.crosses_earnings = bool(ec["crossesEarnings"])
                contract.earnings_warning = ec["earningsWarning"]

            name, tv_url = meta_cache[ticker]
            disp = ticker.replace("-", ".")
            if disp in ticker_profiles:
                ticker_profiles[disp]["name"] = name
                ticker_profiles[disp]["tvUrl"] = tv_url
                if earn_dt and not ticker_profiles[disp].get("earningsDate"):
                    earn_meta = check_earnings_crush_risk(None, earn_dt, ref_date)
                    ticker_profiles[disp]["earningsDate"] = earn_meta["earningsDate"]
                    ticker_profiles[disp]["daysToEarnings"] = earn_meta["daysToEarnings"]
                    # 同步更新該股合約清單的跨財報標示
                    for list_key in ("unusualCalls", "unusualPuts", "smallOtmCalls", "smallOtmPuts"):
                        for c_dict in ticker_profiles[disp].get(list_key) or []:
                            ec2 = check_earnings_crush_risk(c_dict.get("expiry"), earn_dt, ref_date)
                            c_dict["crossesEarnings"] = bool(ec2["crossesEarnings"])
                            c_dict["earningsWarning"] = ec2["earningsWarning"]
                    for s_key in ("swingCall", "swingPut"):
                        sc_dict = ticker_profiles[disp].get(s_key)
                        if isinstance(sc_dict, dict):
                            ec2 = check_earnings_crush_risk(sc_dict.get("expiry"), earn_dt, ref_date)
                            sc_dict["crossesEarnings"] = bool(ec2["crossesEarnings"])
                            sc_dict["earningsWarning"] = ec2["earningsWarning"]

            items.append(
                UnusualCallRadarItem(
                    ticker=ticker,
                    display_code=disp,
                    name=name,
                    close=close_t,
                    pct_change=pct_change,
                    vol_ratio=vol_ratio,
                    contract=contract,
                    tv_url=tv_url,
                )
            )
        return items

    return (
        _to_radar_items(radar2_top_raw),
        _to_radar_items(radar3_top_raw),
        prefiltered_count,
        scanned_count,
        ticker_profiles,
    )


def run_screen(
    market: str,
    batch_size: int = 50,
    delay: float = 1.2,
    hk_min_turnover: Optional[float] = None,
    hk_extra_universe_path: Optional[str] = None,
    hk_smallcap_min_turnover: Optional[float] = None,
) -> Tuple[
    List[StockCandidate],
    int,
    str,
    List[UnusualCallRadarItem],
    List[UnusualCallRadarItem],
    int,
    Dict[str, object],
    bool,
]:
    """
    執行指定市場的選股掃描（含大市 Regime 燈號、RS 相對強弱、ATR 止損、2 年歷史回測與休市重複檢測）。
    """
    prev_snap = _load_existing_snapshot("hk_breakouts_data.json" if market == "HK" else "us_options_data.json")
    prev_trade_date = (prev_snap.get("meta") or {}).get("tradeDate") if isinstance(prev_snap.get("meta"), dict) else None

    effective_hk_min_turnover = hk_min_turnover
    if market == "HK" and effective_hk_min_turnover is None:
        env_min_to = os.environ.get("HK_MIN_AVG_TURNOVER", "").strip()
        if env_min_to:
            try:
                parsed_to = float(env_min_to)
                if parsed_to > 0:
                    effective_hk_min_turnover = parsed_to
            except ValueError:
                logger.warning("略過無效的 HK_MIN_AVG_TURNOVER 環境變數值：%s", env_min_to)

    effective_hk_smallcap_min_turnover: Optional[float] = None
    if market == "HK":
        if hk_smallcap_min_turnover is not None:
            effective_hk_smallcap_min_turnover = (
                float(hk_smallcap_min_turnover) if float(hk_smallcap_min_turnover) > 0 else None
            )
        else:
            env_sc_to = os.environ.get("HK_SMALLCAP_MIN_TURNOVER", "").strip()
            if env_sc_to:
                try:
                    parsed_sc_to = float(env_sc_to)
                    effective_hk_smallcap_min_turnover = parsed_sc_to if parsed_sc_to > 0 else None
                except ValueError:
                    logger.warning("略過無效的 HK_SMALLCAP_MIN_TURNOVER 環境變數值：%s", env_sc_to)
                    effective_hk_smallcap_min_turnover = HK_SMALLCAP_DEFAULT_MIN_TURNOVER_HKD
            else:
                effective_hk_smallcap_min_turnover = HK_SMALLCAP_DEFAULT_MIN_TURNOVER_HKD

    hk_extra_meta = _load_local_hk_extra_metadata(hk_extra_universe_path) if market == "HK" else {}
    universe = get_hk_universe(extra_universe_path=hk_extra_universe_path) if market == "HK" else get_us_universe()
    tickers = list(universe.keys())
    if market == "US":
        for bench_t in ("SPY", "QQQ"):
            if bench_t not in universe:
                tickers.append(bench_t)

    data_map = download_market_data(tickers, batch_size=batch_size, delay=delay)
    latest_date = _determine_latest_market_date(data_map)
    latest_date_str = latest_date.strftime("%Y-%m-%d") if latest_date is not None else datetime.now(HKT).strftime("%Y-%m-%d")
    ref_date = latest_date.date() if latest_date is not None else (datetime.now(HKT).date() if market == "HK" else us_market_today())
    is_dup_date = is_duplicate_trade_date(prev_trade_date, latest_date_str)

    # 計算大盤 Regime 燈號與基準走勢（美股用 SPY，港股用 2800.HK 盈富基金）
    bench_sym = "2800.HK" if market == "HK" else "SPY"
    bench_name = "盈富基金 (恒指代理)" if market == "HK" else "SPY (標普500)"
    bench_df = data_map.get(bench_sym)
    bench_closes = bench_df["Close"].astype(float).tolist() if (bench_df is not None and not bench_df.empty) else []
    market_regime = compute_market_regime(bench_closes, bench_sym, bench_name)
    logger.info(
        "大市燈號 [%s]：%s（收市 %s｜20日 %s%%｜63日 %s%%）",
        bench_sym,
        market_regime.get("labelZh"),
        market_regime.get("close"),
        market_regime.get("ret20dPct"),
        market_regime.get("ret63dPct"),
    )

    # 利用已下載的 2 年日線執行零額外成本五維策略歷史回測
    backtest_summary = _compute_universe_backtest(data_map)
    if backtest_summary.get("ok"):
        h10 = backtest_summary.get("horizon10d", {})
        logger.info(
            "【2年五維回測】共檢驗 %s 隻／%s 次訊號｜10日勝率 %s%%｜均報 %s%%｜Profit Factor %s",
            backtest_summary.get("stocksEvaluated"),
            backtest_summary.get("totalSignals"),
            h10.get("winRatePct"),
            h10.get("avgReturnPct"),
            h10.get("profitFactor"),
        )

    logger.info("基準最新交易日：%s，開始執行五維量價共振篩選（含收市強度 ≥ 0.60 防假突破）...", latest_date_str)

    matches: List[StockCandidate] = []
    for ticker, df in data_map.items():
        if market == "US" and ticker in ("SPY", "QQQ", "IWM"):
            continue
        # 過濾長期停牌或數據過時的股票
        if latest_date is not None and pd.Timestamp(df.index[-1]).normalize() < latest_date:
            continue

        result = check_five_dimensions(
            df,
            min_avg_turnover_20d=effective_hk_min_turnover if market == "HK" else None,
        )
        if result is None:
            continue

        close_t, pct_change, vol_ratio, trade_date_str, close_pos, ema50_ext_pct, is_overextended = result
        fallback_name, exchange_hint = universe.get(ticker, (ticker, ""))
        name, tv_url = enrich_candidate_metadata(ticker, market, fallback_name, exchange_hint)

        hv_atr = compute_hv_and_atr(
            df["High"].astype(float).tolist(),
            df["Low"].astype(float).tolist(),
            df["Close"].astype(float).tolist(),
        )
        rs_63d = compute_relative_strength(df["Close"].astype(float).tolist(), bench_closes) if bench_closes else None
        hk_liq = (
            compute_hk_liquidity_metrics(df, min_avg_turnover_20d=effective_hk_min_turnover)
            if market == "HK"
            else None
        )
        is_hk_smallcap = (market == "HK") and (ticker in hk_extra_meta) and (ticker not in HK_MAJOR_STOCKS)
        if market == "HK" and is_hk_smallcap:
            sc_pass, sc_reason = passes_hk_smallcap_liquidity_filter(
                avg_turnover_20d=hk_liq["avgTurnover20d"] if hk_liq else None,
                turnover_today=hk_liq["turnoverToday"] if hk_liq else None,
                is_smallcap=True,
                min_turnover_hkd=effective_hk_smallcap_min_turnover,
            )
            if not sc_pass:
                logger.info("略過低流動性港股細價股 %s（原因：%s）", ticker, sc_reason)
                continue

        hk_base_score: Optional[int] = None
        hk_chip_eval: Optional[Dict[str, object]] = None
        if market == "HK":
            hk_base_score = compute_hk_five_dim_base_score(vol_ratio, close_pos, rs_63d, is_overextended)
            hk_chip_eval = evaluate_hk_chip_and_corp_signals(hk_extra_meta.get(ticker), base_score=hk_base_score)

        display_code = ticker.replace(".HK", "") if market == "HK" else ticker.replace("-", ".")
        hk_guide = build_hk_option_guidance(ticker, close_t, ref_date) if market == "HK" else None
        matches.append(
            StockCandidate(
                ticker=ticker,
                display_code=display_code,
                name=name,
                close=close_t,
                pct_change=pct_change,
                vol_ratio=vol_ratio,
                tv_url=tv_url,
                trade_date=trade_date_str,
                hk_option_guide=hk_guide,
                close_pos=close_pos,
                ema50_ext_pct=ema50_ext_pct,
                is_overextended=is_overextended,
                atr14=hv_atr["atr14"],
                stop_loss=hv_atr["stopLoss"],
                hv20_pct=hv_atr["hv20Pct"],
                rs_63d_pct=rs_63d,
                avg_turnover_20d=hk_liq["avgTurnover20d"] if hk_liq else None,
                turnover_today=hk_liq["turnoverToday"] if hk_liq else None,
                liquidity_tier=hk_liq["liquidityTier"] if hk_liq else None,
                liquidity_label_zh=hk_liq["liquidityLabelZh"] if hk_liq else None,
                passes_liquidity=bool(hk_liq["passesLiquidity"]) if hk_liq else True,
                from_extra_pool=is_hk_smallcap,
                base_score=hk_base_score,
                chip_corp_score_delta=int(hk_chip_eval["chipCorpScoreDelta"]) if hk_chip_eval else 0,
                composite_score=hk_chip_eval["compositeScore"] if hk_chip_eval else None,
                ccass_top5_pct=hk_chip_eval["ccassTop5Pct"] if hk_chip_eval else None,
                ccass_top10_pct=hk_chip_eval["ccassTop10Pct"] if hk_chip_eval else None,
                ccass_top5_delta_5d=hk_chip_eval["ccassTop5Delta5d"] if hk_chip_eval else None,
                corp_action_status=hk_chip_eval["corpActionStatus"] if hk_chip_eval else None,
                corp_action_summary=hk_chip_eval["corpActionSummary"] if hk_chip_eval else None,
                sdi_status=hk_chip_eval["sdiStatus"] if hk_chip_eval else None,
                sdi_summary=hk_chip_eval["sdiSummary"] if hk_chip_eval else None,
                chip_corp_tags=list(hk_chip_eval["chipCorpTags"]) if hk_chip_eval else [],
            )
        )

    # 港股依綜合共振＋籌碼財技評分優先排序（同分以量比決勝）；美股按量比倍數排序
    if market == "HK":
        matches.sort(key=lambda item: (item.composite_score if item.composite_score is not None else 0, item.vol_ratio), reverse=True)
    else:
        matches.sort(key=lambda item: item.vol_ratio, reverse=True)
    logger.info("五維篩選完成：共掃描 %d 隻有效股票，命中 %d 隻符合五維共振。", len(data_map), len(matches))

    # 港股模式：另外執行「做淡破位」影子掃描（不發 Telegram、不混入做多統計），並輸出港股戰情室靜態數據檔
    if market == "HK":
        bear_candidates: List[HKBearCandidate] = []
        for ticker, df in data_map.items():
            if latest_date is not None and pd.Timestamp(df.index[-1]).normalize() < latest_date:
                continue
            bear_res = check_hk_bear_breakdown(df)
            if bear_res is None:
                continue
            b_close, b_pct, b_vol_ratio, b_trade_date, b_close_pos, b_avg_to_m = bear_res
            fallback_name, exchange_hint = universe.get(ticker, (ticker, "HKEX"))
            b_name, b_tv_url = enrich_candidate_metadata(ticker, "HK", fallback_name, exchange_hint)
            b_hv_atr = compute_hv_and_atr(
                df["High"].astype(float).tolist(),
                df["Low"].astype(float).tolist(),
                df["Close"].astype(float).tolist(),
            )
            b_atr14 = b_hv_atr["atr14"]
            b_stop_loss = (
                round(b_close + 1.5 * b_atr14, 2)
                if (b_atr14 is not None and math.isfinite(b_atr14) and b_atr14 > 0)
                else None
            )
            if _compute_hk_stop_loss_pct(b_close, b_stop_loss, direction="SHORT") is None:
                b_stop_loss = None
            b_display_code = ticker.replace(".HK", "")
            bear_candidates.append(
                HKBearCandidate(
                    ticker=ticker,
                    display_code=b_display_code,
                    name=b_name,
                    close=b_close,
                    pct_change=b_pct,
                    vol_ratio=b_vol_ratio,
                    close_pos=b_close_pos,
                    avg_turnover_20d_m=b_avg_to_m,
                    atr14=b_atr14,
                    stop_loss=b_stop_loss,
                    tv_url=b_tv_url,
                    trade_date=b_trade_date,
                )
            )
        bear_candidates.sort(key=lambda item: item.vol_ratio, reverse=True)
        logger.info(
            "【港股影子做淡掃描】命中 %d 隻做淡破位候選（純寫入快照觀察，不發送 Telegram）",
            len(bear_candidates),
        )

        bear_backtest = _compute_hk_bear_backtest(data_map)
        if bear_backtest.get("ok"):
            bh10 = bear_backtest.get("horizon10d", {})
            logger.info(
                "【2年港股做淡影子回測】共檢驗 %s 隻／%s 次訊號｜10日做淡勝率 %s%%｜均報 %s%%｜Profit Factor %s",
                bear_backtest.get("stocksEvaluated"),
                bear_backtest.get("totalSignals"),
                bh10.get("winRatePct"),
                bh10.get("avgReturnPct"),
                bh10.get("profitFactor"),
            )

        try:
            export_hk_dashboard_snapshot(
                trade_date=latest_date_str,
                scanned_count=len(data_map),
                candidates=matches,
                market_regime=market_regime,
                backtest_summary=backtest_summary,
                data_map=data_map,
                min_avg_turnover_20d=effective_hk_min_turnover,
                bear_candidates=bear_candidates,
                bear_backtest=bear_backtest,
                extra_universe_path=hk_extra_universe_path,
                smallcap_min_turnover_hkd=effective_hk_smallcap_min_turnover,
            )
        except Exception as exc:
            logger.warning("輸出港股戰情室數據檔時發生非致命錯誤：%s", exc)
        return matches, len(data_map), latest_date_str, [], [], 0, market_regime, is_dup_date

    # 美股模式：啟動三雷達（雷達一期權分析 + 雷達二機構大額異動 + 雷達三小資金 OTM 異動榜）
    part1_chains = enrich_us_breakout_options(matches, ref_date=ref_date)

    exclude_tickers = {stock.ticker for stock in matches}
    radar2_items, radar3_items, radar_prefiltered, _, ticker_profiles = run_us_unusual_call_radar(
        data_map=data_map,
        universe=universe,
        exclude_tickers=exclude_tickers,
        latest_date=latest_date,
        ref_date=ref_date,
        part1_candidates=matches,
        part1_chains=part1_chains,
        bench_closes=bench_closes,
    )

    try:
        export_us_dashboard_snapshot(
            trade_date=latest_date_str,
            scanned_count=len(data_map),
            prefiltered_count=radar_prefiltered,
            part1_candidates=matches,
            radar2_items=radar2_items,
            radar3_items=radar3_items,
            ticker_profiles=ticker_profiles,
            market_regime=market_regime,
            backtest_summary=backtest_summary,
            data_map=data_map,
        )
    except Exception as exc:
        logger.warning("輸出戰情室網站數據檔時發生非致命錯誤：%s", exc)

    return matches, len(data_map), latest_date_str, radar2_items, radar3_items, radar_prefiltered, market_regime, is_dup_date


# ---------------------------------------------------------------------------
# Notification Formatting & Delivery (Telegram Bot API + Terminal Fallback)
# ---------------------------------------------------------------------------
def build_telegram_messages(
    market: str,
    candidates: List[StockCandidate],
    scanned_count: int,
    trade_date: str,
    market_regime: Optional[Dict[str, object]] = None,
) -> List[str]:
    """將篩選結果格式化為清晰易讀的 Telegram HTML 訊息（附大市燈號、ATR 止損、RS 強弱與乖離警戒）。"""
    market_label = "🇭🇰 港股市場 (HK)" if market == "HK" else "🇺🇸 美股市場 (US)"
    currency = "HK$" if market == "HK" else "$"
    regime_line = ""
    if market_regime:
        regime_line = (
            f"🧭 大市燈號：<b>{html.escape(str(market_regime.get('labelZh', '')))}</b>"
            f"（{html.escape(str(market_regime.get('benchmark', '')))} {market_regime.get('close', '')}）\n"
        )

    if not candidates:
        msg = (
            f"<b>📊 五維量價共振選股快報｜{market_label}</b>\n"
            f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
            f"{regime_line}"
            f"🔍 掃描股數：{scanned_count} 隻\n\n"
            f"📭 <b>今日無符合共振條件股份</b>\n"
            f"<i>（系統運行正常，請繼續耐心等待高勝率共振訊號）</i>"
        )
        return [msg]

    header = (
        f"<b>🚀 五維量價共振選股快報｜{market_label}</b>\n"
        f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
        f"{regime_line}"
        f"🔍 掃描股數：{scanned_count} 隻｜🎯 命中：<b>{len(candidates)} 隻</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    footer = (
        "\n<i>📌 策略：收市&gt;EMA50&gt;SMA200｜強陽收市(≥60%)｜破20日高｜量比≥1.5x｜前3日VCP縮量</i>"
    )

    messages: List[str] = []
    current = header

    for idx, stock in enumerate(candidates, start=1):
        code_str = f"{stock.display_code}.HK" if market == "HK" else stock.display_code
        hk_extra = ""
        if market == "HK" and stock.hk_option_guide is not None:
            g = stock.hk_option_guide
            if g.in_whitelist and g.strike_low is not None and g.strike_high is not None and g.expiry_label:
                strike_range = (
                    _format_hk_strike(g.strike_low)
                    if abs(g.strike_low - g.strike_high) < 1e-6
                    else f"{_format_hk_strike(g.strike_low)} – {_format_hk_strike(g.strike_high)}"
                )
                hk_extra = (
                    f"   🎯 輕微價外 Call 參考行權價：<b>{html.escape(strike_range)}</b>\n"
                    f"   📆 建議到期月份：<b>{html.escape(g.expiry_label)}</b>\n"
                    f"   💡 <i>若單張期權成本過高，可改看距收回價 6%–10% 以上、街貨 &lt; 30% 之牛證</i>\n"
                )
            else:
                hk_extra = "   💡 <i>期權流動性一般，建議以正股操作為主</i>\n"
            if g.settlement_warning:
                hk_extra += f"   🗓️ <i>⚠️ {html.escape(g.settlement_warning)}</i>\n"
        if market == "HK" and stock.chip_corp_tags:
            tag_labels = " ｜ ".join(html.escape(str(t.get("label", ""))) for t in stock.chip_corp_tags if t.get("label"))
            if tag_labels:
                delta_str = f"（{stock.chip_corp_score_delta:+d}分）" if stock.chip_corp_score_delta else ""
                hk_extra += f"   🏷️ <b>籌碼／財技{delta_str}：</b>{tag_labels}\n"

        risk_bits: List[str] = []
        dist_pct = _compute_hk_stop_loss_pct(stock.close, stock.stop_loss, direction="LONG")
        if dist_pct is not None and stock.stop_loss is not None:
            risk_bits.append(f"止損參考 {currency}{float(stock.stop_loss):,.2f} (-{dist_pct:.2f}%)")
        if (
            market == "HK"
            and isinstance(stock.avg_turnover_20d, (int, float))
            and not isinstance(stock.avg_turnover_20d, bool)
            and math.isfinite(stock.avg_turnover_20d)
            and stock.avg_turnover_20d >= 0
        ):
            liq_lbl = f" {stock.liquidity_label_zh}" if stock.liquidity_label_zh else ""
            risk_bits.append(f"20日均額 {_format_hk_turnover(stock.avg_turnover_20d)}{liq_lbl}")
        if (
            isinstance(stock.rs_63d_pct, (int, float))
            and not isinstance(stock.rs_63d_pct, bool)
            and math.isfinite(stock.rs_63d_pct)
        ):
            risk_bits.append(f"RS {float(stock.rs_63d_pct):+.1f}%")
        if (
            stock.is_overextended
            and isinstance(stock.ema50_ext_pct, (int, float))
            and not isinstance(stock.ema50_ext_pct, bool)
            and math.isfinite(stock.ema50_ext_pct)
        ):
            risk_bits.append(f"⚠️距EMA50 +{float(stock.ema50_ext_pct):.1f}%追高警戒")
        risk_line = f"   🛡️ {' ｜ '.join(risk_bits)}\n" if risk_bits else ""

        close_str = (
            f"{currency}{float(stock.close):,.2f}"
            if (isinstance(stock.close, (int, float)) and not isinstance(stock.close, bool) and math.isfinite(stock.close))
            else "--"
        )
        pct_str = (
            f"+{float(stock.pct_change):.2f}%"
            if (isinstance(stock.pct_change, (int, float)) and not isinstance(stock.pct_change, bool) and math.isfinite(stock.pct_change))
            else "--"
        )
        vol_str = (
            f"{float(stock.vol_ratio):.2f} 倍"
            if (isinstance(stock.vol_ratio, (int, float)) and not isinstance(stock.vol_ratio, bool) and math.isfinite(stock.vol_ratio))
            else "--"
        )

        block = (
            f"{idx}. <b>{html.escape(code_str)}</b> {html.escape(stock.name)}\n"
            f"   💰 收市價：<b>{close_str}</b> ｜ "
            f"📈 漲幅：<b>{pct_str}</b>\n"
            f"   🔥 量比：<b>{vol_str}</b> ｜ "
            f"<a href=\"{html.escape(stock.tv_url, quote=True)}\">📊 TradingView 圖表</a>\n"
            f"{risk_line}"
            f"{hk_extra}\n"
        )

        # Telegram 單則訊息上限為 4096 字元，預留空間給頁尾
        if len(current) + len(block) + len(footer) > 3900:
            messages.append(current.rstrip())
            current = f"<b>🚀 五維量價共振選股快報（續）｜{market_label}</b>\n━━━━━━━━━━━━━━━━━━\n"

        current += block

    current = current.rstrip() + "\n" + footer.lstrip("\n")
    messages.append(current)
    return messages


def format_plain_report(
    market: str,
    candidates: List[StockCandidate],
    scanned_count: int,
    trade_date: str,
    market_regime: Optional[Dict[str, object]] = None,
) -> str:
    """產生終端機易讀的純文字報告。"""
    market_label = "港股市場 (HK)" if market == "HK" else "美股市場 (US)"
    currency = "HK$" if market == "HK" else "$"

    lines = [
        "=" * 68,
        f"五維量價共振選股快報 | {market_label}",
        f"交易日期：{trade_date} | 掃描有效股數：{scanned_count} 隻 | 命中：{len(candidates)} 隻",
    ]
    if market_regime:
        lines.append(f"大市燈號：{market_regime.get('labelZh')} ({market_regime.get('benchmark')} {market_regime.get('close')})")
    lines.append("=" * 68)

    if not candidates:
        lines.append("今日無符合共振條件股份。")
    else:
        for idx, stock in enumerate(candidates, start=1):
            code_str = f"{stock.display_code}.HK" if market == "HK" else stock.display_code
            sl_pct_plain = _compute_hk_stop_loss_pct(stock.close, stock.stop_loss, direction="LONG")
            close_plain = (
                f"{currency}{float(stock.close):,.2f}"
                if (isinstance(stock.close, (int, float)) and not isinstance(stock.close, bool) and math.isfinite(stock.close))
                else "--"
            )
            pct_plain = (
                f"+{float(stock.pct_change):.2f}%"
                if (isinstance(stock.pct_change, (int, float)) and not isinstance(stock.pct_change, bool) and math.isfinite(stock.pct_change))
                else "--"
            )
            vol_plain = (
                f"{float(stock.vol_ratio):.2f} 倍"
                if (isinstance(stock.vol_ratio, (int, float)) and not isinstance(stock.vol_ratio, bool) and math.isfinite(stock.vol_ratio))
                else "--"
            )
            entry = (
                f"{idx:>2}. {code_str:<10} {stock.name}\n"
                f"    收市價：{close_plain} | "
                f"漲幅：{pct_plain} | "
                f"量比：{vol_plain} | "
                f"ATR止損：{currency}{float(stock.stop_loss):,.2f} (-{sl_pct_plain:.2f}%)"
                if (sl_pct_plain is not None and stock.stop_loss is not None)
                else f"{idx:>2}. {code_str:<10} {stock.name}\n"
                f"    收市價：{close_plain} | "
                f"漲幅：{pct_plain} | "
                f"量比：{vol_plain}"
            )
            entry += f"\n    TradingView：{stock.tv_url}"
            if market == "HK" and stock.avg_turnover_20d is not None:
                liq_lbl = f"（{stock.liquidity_label_zh}）" if stock.liquidity_label_zh else ""
                entry += f"\n    20日均額：{_format_hk_turnover(stock.avg_turnover_20d)}{liq_lbl}"
            if market == "HK" and stock.hk_option_guide is not None:
                g = stock.hk_option_guide
                if g.in_whitelist and g.strike_low is not None and g.strike_high is not None and g.expiry_label:
                    strike_range = (
                        _format_hk_strike(g.strike_low)
                        if abs(g.strike_low - g.strike_high) < 1e-6
                        else f"{_format_hk_strike(g.strike_low)} – {_format_hk_strike(g.strike_high)}"
                    )
                    entry += (
                        f"\n    輕微價外 Call 參考行權價：{strike_range} | 建議到期：{g.expiry_label}\n"
                        f"    提示：若單張期權成本過高，可改看距收回價 6%–10% 以上、街貨 < 30% 之牛證"
                    )
                else:
                    entry += "\n    提示：期權流動性一般，建議以正股操作為主"
                if g.settlement_warning:
                    entry += f"\n    結算警示：{g.settlement_warning}"
            if market == "HK" and stock.chip_corp_tags:
                tag_labels = " | ".join(str(t.get("label", "")) for t in stock.chip_corp_tags if t.get("label"))
                if tag_labels:
                    delta_str = f" ({stock.chip_corp_score_delta:+d}分)" if stock.chip_corp_score_delta else ""
                    entry += f"\n    籌碼／財技{delta_str}：{tag_labels}"
            lines.append(entry)
    lines.append("=" * 68)
    return "\n".join(lines)


def _format_contract_risk_tags_html(c: UnusualCallContract) -> str:
    tags: List[str] = []
    if _is_finite_nonneg(c.spread_pct):
        tags.append(f"價差 {float(c.spread_pct):.1f}%")
    if c.side_bias == "BUY_LEAN":
        tags.append("🟢偏主動買")
    elif c.side_bias == "SELL_LEAN":
        tags.append("🟡慎防賣方收租")
    if _is_finite_positive(c.iv_hv_ratio):
        tags.append(f"IV/HV {float(c.iv_hv_ratio):.2f}x")
    if c.crosses_earnings:
        tags.append("⚠️跨財報IV Crush")
    return ("   🛡️ <i>" + " ｜ ".join(html.escape(t) for t in tags) + "</i>\n") if tags else ""


def build_us_dual_radar_telegram_messages(
    candidates: List[StockCandidate],
    radar_items: List[UnusualCallRadarItem],
    small_otm_items: List[UnusualCallRadarItem],
    scanned_count: int,
    radar_prefiltered: int,
    trade_date: str,
    market_regime: Optional[Dict[str, object]] = None,
) -> List[str]:
    """將美股三雷達結果格式化為清晰易讀的 Telegram HTML 訊息（附大市燈號、價差、IV/HV、財報防雷）。"""
    regime_line = ""
    if market_regime:
        regime_line = (
            f"🧭 大市燈號：<b>{html.escape(str(market_regime.get('labelZh', '')))}</b>"
            f"（{html.escape(str(market_regime.get('benchmark', '')))} {market_regime.get('close', '')}）\n"
        )
    header = (
        f"<b>🇺🇸 美股三雷達選股快報 (US Triple Radar)</b>\n"
        f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
        f"{regime_line}"
        f"🔍 掃描股數：{scanned_count} 隻｜活躍初篩：{radar_prefiltered} 隻\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    footer = (
        "<i>📌 雷達一：五維強陽共振＋Call大單＋微價內波段參考＋ATR止損\n"
        "📌 雷達二：機構大額資金異動（OI≥10｜Vol/OI≥1.5x｜金額≥$100K｜中價計值）\n"
        "📌 雷達三：小資金高爆發OTM（14–35天｜+2%~8%｜單價≤$3.5｜張數≥500｜Vol/OI≥2x）</i>"
    )

    blocks: List[str] = []

    # --- 第一部分：五維量價共振突破名單 ---
    blocks.append(f"<b>【雷達一】🚀 五維量價共振突破名單（命中 {len(candidates)} 隻）</b>\n\n")
    if not candidates:
        blocks.append("📭 今日無符合五維共振條件股份\n\n")
    else:
        for idx, stock in enumerate(candidates, start=1):
            if stock.unusual_call is not None:
                uc = stock.unusual_call
                unusual_line = (
                    f"   ⚡ Call 大單：<b>{html.escape(uc.expiry)} {_format_strike(uc.strike)}C</b> ｜ "
                    f"Vol/OI <b>{uc.vol_oi_ratio:.2f} 倍</b> ｜ "
                    f"估算 <b>{_format_usd(uc.est_notional)}</b>\n"
                    f"{_format_contract_risk_tags_html(uc)}"
                )
            else:
                unusual_line = "   ⚡ Call 大單：<i>暫無顯著期權大單異動</i>\n"

            if stock.swing_call is not None:
                sc = stock.swing_call
                iv_text = f"{float(sc.iv_pct):.1f}%" if _is_finite_positive(sc.iv_pct) else "N/A"
                iv_extra = f"（{sc.iv_verdict_zh}）" if sc.iv_verdict_zh else ""
                earn_tag = " ⚠️跨財報" if sc.crosses_earnings else ""
                swing_line = (
                    f"   🎯 波段參考(21-45天微價內)：<b>{html.escape(sc.expiry)} {_format_strike(sc.strike)}C</b> ｜ "
                    f"中價 <b>${sc.last_price:,.2f}</b> ｜ IV <b>{iv_text}</b>{html.escape(iv_extra)}{earn_tag}\n"
                )
            else:
                swing_line = "   🎯 波段參考(21-45天微價內)：<i>暫無合適微價內 Call 合約</i>\n"

            tech_bits: List[str] = []
            if _is_finite_positive(stock.stop_loss):
                tech_bits.append(f"ATR止損 ${float(stock.stop_loss):,.2f}")
            if stock.rs_63d_pct is not None and not isinstance(stock.rs_63d_pct, bool) and math.isfinite(float(stock.rs_63d_pct)):
                tech_bits.append(f"RS {float(stock.rs_63d_pct):+.1f}%")
            if (
                stock.is_overextended
                and stock.ema50_ext_pct is not None
                and not isinstance(stock.ema50_ext_pct, bool)
                and math.isfinite(float(stock.ema50_ext_pct))
            ):
                tech_bits.append(f"⚠️乖離+{float(stock.ema50_ext_pct):.1f}%")
            tech_line = f"   🧭 {' ｜ '.join(tech_bits)}\n" if tech_bits else ""

            blocks.append(
                f"{idx}. <b>{html.escape(stock.display_code)}</b> {html.escape(stock.name)}\n"
                f"   💰 收市價：<b>${stock.close:,.2f}</b> ｜ "
                f"📈 漲幅：<b>+{stock.pct_change:.2f}%</b> ｜ "
                f"🔥 量比：<b>{stock.vol_ratio:.2f} 倍</b>\n"
                f"{tech_line}"
                f"{unusual_line}"
                f"{swing_line}"
                f"   📊 <a href=\"{html.escape(stock.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    # --- 第二部分：機構大額資金異動 ---
    blocks.append(
        "━━━━━━━━━━━━━━━━━━\n"
        f"<b>【雷達二】⚡ 機構大額資金異動榜（Top {len(radar_items)}）</b>\n\n"
    )
    if not radar_items:
        blocks.append("📭 今日暫無符合機構大單標準之獨立異動股\n\n")
    else:
        for idx, item in enumerate(radar_items, start=1):
            c = item.contract
            pct_str = f"{item.pct_change:+.2f}%"
            blocks.append(
                f"{idx}. <b>{html.escape(item.display_code)}</b> {html.escape(item.name)}（正股 <b>{pct_str}</b>）\n"
                f"   📜 異動合約：<b>{html.escape(c.expiry)} {_format_strike(c.strike)}C</b>\n"
                f"   🔥 Vol/OI：<b>{c.vol_oi_ratio:.2f} 倍</b> ｜ "
                f"💵 估算成交額：<b>{_format_usd(c.est_notional)}</b>\n"
                f"{_format_contract_risk_tags_html(c)}"
                f"   📊 <a href=\"{html.escape(item.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    # --- 第三部分：小資金高爆發 OTM 異動榜 (Top 5) ---
    blocks.append(
        "━━━━━━━━━━━━━━━━━━\n"
        f"<b>【雷達三】🔥 小資金高爆發 OTM 異動榜（Top {len(small_otm_items)}）</b>\n\n"
    )
    if not small_otm_items:
        blocks.append("📭 今日暫無符合小資金輕微價外 OTM 標準之異動合約\n\n")
    else:
        for idx, item in enumerate(small_otm_items, start=1):
            c = item.contract
            pct_str = f"{item.pct_change:+.2f}%"
            blocks.append(
                f"{idx}. <b>{html.escape(item.display_code)}</b> {html.escape(item.name)}（正股 <b>{pct_str}</b>）\n"
                f"   🎯 輕微價外合約：<b>{html.escape(c.expiry)} {_format_strike(c.strike)}C</b>（單價 <b>${c.last_price:.2f}</b>）\n"
                f"   📦 成交張數：<b>{c.volume:,} 張</b> ｜ "
                f"🔥 Vol/OI：<b>{c.vol_oi_ratio:.2f} 倍</b> ｜ "
                f"💵 <b>{_format_usd(c.est_notional)}</b>\n"
                f"{_format_contract_risk_tags_html(c)}"
                f"   📊 <a href=\"{html.escape(item.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    messages: List[str] = []
    current = header
    for block in blocks:
        if len(current) + len(block) + len(footer) > 3900:
            messages.append(current.rstrip())
            current = "<b>🇺🇸 美股三雷達選股快報（續）</b>\n━━━━━━━━━━━━━━━━━━\n"
        current += block

    current = current.rstrip() + "\n\n" + footer
    messages.append(current)
    return messages


def format_us_dual_radar_plain_report(
    candidates: List[StockCandidate],
    radar_items: List[UnusualCallRadarItem],
    small_otm_items: List[UnusualCallRadarItem],
    scanned_count: int,
    radar_prefiltered: int,
    trade_date: str,
    market_regime: Optional[Dict[str, object]] = None,
) -> str:
    """產生美股三雷達終端機純文字報告。"""
    lines = [
        "=" * 74,
        "美股三雷達選股快報 | US Triple Radar",
        f"交易日期：{trade_date} | 掃描有效股數：{scanned_count} 隻 | 活躍初篩：{radar_prefiltered} 隻",
    ]
    if market_regime:
        lines.append(f"大市燈號：{market_regime.get('labelZh')} ({market_regime.get('benchmark')} {market_regime.get('close')})")
    lines.extend(
        [
            "=" * 74,
            f"【雷達一】五維量價共振突破名單（命中 {len(candidates)} 隻）",
            "-" * 74,
        ]
    )

    if not candidates:
        lines.append("今日無符合五維共振條件股份。")
    else:
        for idx, stock in enumerate(candidates, start=1):
            lines.append(
                f"{idx:>2}. {stock.display_code:<8} {stock.name}\n"
                f"    收市價：${stock.close:,.2f} | 漲幅：+{stock.pct_change:.2f}% | 量比：{stock.vol_ratio:.2f} 倍"
            )
            if stock.unusual_call is not None:
                uc = stock.unusual_call
                earn_tag = " | ⚠️跨財報" if uc.crosses_earnings else ""
                lines.append(
                    f"    Call 大單：{uc.expiry} {_format_strike(uc.strike)}C | "
                    f"Vol/OI：{uc.vol_oi_ratio:.2f} 倍 | 估算成交額：{_format_usd(uc.est_notional)}{earn_tag}"
                )
            else:
                lines.append("    Call 大單：暫無顯著期權大單異動")

            if stock.swing_call is not None:
                sc = stock.swing_call
                iv_text = f"{float(sc.iv_pct):.1f}%" if _is_finite_positive(sc.iv_pct) else "N/A"
                earn_tag = " | ⚠️跨財報" if sc.crosses_earnings else ""
                lines.append(
                    f"    波段參考(21-45天微價內)：{sc.expiry} {_format_strike(sc.strike)}C | "
                    f"報價：${sc.last_price:,.2f} | IV：{iv_text}{earn_tag}"
                )
            else:
                lines.append("    波段參考(21-45天微價內)：暫無合適微價內 Call 合約")

            lines.append(f"    TradingView：{stock.tv_url}")

    lines.extend(
        [
            "-" * 74,
            f"【雷達二】機構大額資金異動榜（Top {len(radar_items)}）",
            "-" * 74,
        ]
    )

    if not radar_items:
        lines.append("今日暫無符合機構大單標準（OI >= 10、Vol/OI >= 1.5 倍且成交額 >= $100,000）之異動股。")
    else:
        for idx, item in enumerate(radar_items, start=1):
            c = item.contract
            lines.append(
                f"{idx:>2}. {item.display_code:<8} {item.name}（正股 {item.pct_change:+.2f}%）\n"
                f"    異動合約：{c.expiry} {_format_strike(c.strike)}C | "
                f"Vol/OI：{c.vol_oi_ratio:.2f} 倍 | 估算成交額：{_format_usd(c.est_notional)}\n"
                f"    TradingView：{item.tv_url}"
            )

    lines.extend(
        [
            "-" * 74,
            f"【雷達三】小資金高爆發 OTM 異動榜（Top {len(small_otm_items)}）",
            "-" * 74,
        ]
    )

    if not small_otm_items:
        lines.append("今日暫無符合小資金輕微價外 OTM 標準（單價 <= $3.50、張數 >= 500、Vol/OI >= 2.0）之合約。")
    else:
        for idx, item in enumerate(small_otm_items, start=1):
            c = item.contract
            lines.append(
                f"{idx:>2}. {item.display_code:<8} {item.name}（正股 {item.pct_change:+.2f}%）\n"
                f"    輕微價外合約：{c.expiry} {_format_strike(c.strike)}C | 合約單價：${c.last_price:.2f} | "
                f"成交張數：{c.volume:,} 張 | Vol/OI：{c.vol_oi_ratio:.2f} 倍 | 估算成交額：{_format_usd(c.est_notional)}\n"
                f"    TradingView：{item.tv_url}"
            )

    lines.append("=" * 74)
    return "\n".join(lines)


def send_telegram_messages(bot_token: str, chat_id: str, messages: List[str]) -> None:
    """透過 Telegram Bot API 發送 HTML 訊息，內含重試機制。"""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for idx, text in enumerate(messages, start=1):
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        for attempt in range(1, 4):
            try:
                resp = requests.post(url, json=payload, timeout=20)
                resp.raise_for_status()
                logger.info("Telegram 訊息 (%d/%d) 發送成功！", idx, len(messages))
                break
            except Exception as exc:
                logger.warning(
                    "Telegram 發送失敗 (訊息 %d/%d，第 %d/3 次)：%s",
                    idx,
                    len(messages),
                    attempt,
                    exc,
                )
                if attempt < 3:
                    time.sleep(2 * attempt)
                else:
                    raise
        if idx < len(messages):
            time.sleep(0.5)


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="港美股五維量價共振全自動選股機械人",
    )
    parser.add_argument(
        "--market",
        type=str.upper,
        choices=["HK", "US"],
        required=True,
        help="指定掃描市場：HK（港股）或 US（美股）",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="每批下載股票數量（預設 50）",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.2,
        help="批次間基礎延遲秒數（預設 1.2）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="僅於終端機列印結果，不發送 Telegram 通知",
    )
    parser.add_argument(
        "--force-notify",
        action="store_true",
        help="即使交易日與上次相同（休市日），仍強制發送 Telegram 通知",
    )
    parser.add_argument(
        "--hk-min-turnover",
        type=float,
        default=None,
        help="港股 20 日均額可選門檻（港元，例如 20000000 代表 2,000 萬港元）；未設則僅顯示不阻擋",
    )
    parser.add_argument(
        "--hk-smallcap-min-turnover",
        type=float,
        default=None,
        help=f"港股細價副池最小成交額門檻（港元，保守預設 {int(HK_SMALLCAP_DEFAULT_MIN_TURNOVER_HKD)}；設 0 停用；缺數據不誤殺）",
    )
    parser.add_argument(
        "--hk-extra-universe",
        type=str,
        default=None,
        help="港股可選本地補充清單 JSON 路徑（預設讀取 docs/data/hk_extra_universe.json）",
    )
    return parser.parse_args()


def main() -> int:
    # 確保 Windows 終端機 UTF-8 輸出不亂碼
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    args = parse_args()
    start_time = time.monotonic()
    logger.info("啟動五維量價共振選股機械人（目標市場：%s）", args.market)

    (
        candidates,
        scanned_count,
        trade_date,
        radar_items,
        small_otm_items,
        radar_prefiltered,
        market_regime,
        is_dup_date,
    ) = run_screen(
        market=args.market,
        batch_size=args.batch_size,
        delay=args.delay,
        hk_min_turnover=args.hk_min_turnover,
        hk_extra_universe_path=args.hk_extra_universe,
        hk_smallcap_min_turnover=args.hk_smallcap_min_turnover,
    )

    if args.market == "HK":
        plain_report = format_plain_report(args.market, candidates, scanned_count, trade_date, market_regime=market_regime)
    else:
        plain_report = format_us_dual_radar_plain_report(
            candidates=candidates,
            radar_items=radar_items,
            small_otm_items=small_otm_items,
            scanned_count=scanned_count,
            radar_prefiltered=radar_prefiltered,
            trade_date=trade_date,
            market_regime=market_regime,
        )

    elapsed = time.monotonic() - start_time
    logger.info("本次掃描總耗時：%.1f 秒", elapsed)
    print("\n" + plain_report + "\n")

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if args.dry_run or not bot_token or not chat_id:
        if not args.dry_run:
            logger.info("未偵測到 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 環境變數，已於終端機直接輸出結果。")
        else:
            logger.info("Dry-run 模式：略過 Telegram 推送。")
        return 0

    if is_dup_date and not args.force_notify:
        logger.info(
            "偵測到最新交易日 (%s) 與前次已推送快照相同（休市日或尚未收市），已自動跳過重複 Telegram 推送（可加 --force-notify 強制發送）。",
            trade_date,
        )
        return 0

    if args.market == "HK":
        tg_messages = build_telegram_messages(args.market, candidates, scanned_count, trade_date, market_regime=market_regime)
    else:
        tg_messages = build_us_dual_radar_telegram_messages(
            candidates=candidates,
            radar_items=radar_items,
            small_otm_items=small_otm_items,
            scanned_count=scanned_count,
            radar_prefiltered=radar_prefiltered,
            trade_date=trade_date,
            market_regime=market_regime,
        )
    send_telegram_messages(bot_token, chat_id, tg_messages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
