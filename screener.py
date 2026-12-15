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
from dataclasses import asdict, dataclass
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
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
import numpy as np
import pandas as pd
import requests
import yfinance as yf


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


@dataclass
class SwingCallSuggestion:
    expiry: str
    strike: float
    last_price: float
    iv_pct: Optional[float]
    dte: int


@dataclass
class HKOptionGuidance:
    in_whitelist: bool
    strike_low: Optional[float] = None
    strike_high: Optional[float] = None
    expiry_label: Optional[str] = None
    dte: Optional[int] = None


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


def get_hk_universe() -> Dict[str, Tuple[str, str]]:
    """
    載入港股主要藍籌與高流動性中型股清單，並嘗試從 Wikipedia 補充最新恒指成份股。
    回傳：{yf_ticker: (company_name, "HKEX")}
    """
    universe: Dict[str, Tuple[str, str]] = {
        ticker: (name, "HKEX") for ticker, name in HK_MAJOR_STOCKS.items()
    }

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
                            num = int(match.group(0))
                            yf_sym = f"{num:04d}.HK"
                            if yf_sym not in universe:
                                universe[yf_sym] = (cols[name_idx].strip() or yf_sym, "HKEX")
                                added += 1
            if added > 0:
                logger.info("已從 Wikipedia 補充最新恒指成份股：%d 隻", added)
        except Exception as exc:
            logger.warning("補充恒指成份股失敗（已使用內置完整名單）：%s", exc)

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


def check_five_dimensions(df: pd.DataFrame) -> Optional[Tuple[float, float, float, str]]:
    """
    嚴格檢查單一股票最新一個交易日是否同時滿足五維量價共振條件。
    若通過，回傳 (close_t, pct_change, vol_ratio, trade_date_str)；否則回傳 None。
    """
    # 需要至少 201 根 K 線以確保 SMA(200) 及過去 20 日窗格完整有效
    if len(df) < 201:
        return None

    close_series = df["Close"].astype(float)
    open_series = df["Open"].astype(float)
    high_series = df["High"].astype(float)
    vol_series = df["Volume"].astype(float)

    ema50 = close_series.ewm(span=50, adjust=False).mean()
    sma200 = close_series.rolling(window=200).mean()

    close_t = float(close_series.iloc[-1])
    open_t = float(open_series.iloc[-1])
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
    cond_2 = (close_t > close_prev) and (close_t > open_t)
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

    pct_change = ((close_t - close_prev) / close_prev) * 100.0
    trade_date_str = pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d")
    return close_t, pct_change, vol_ratio, trade_date_str


# ---------------------------------------------------------------------------
# Metadata & TradingView URL Builder
# ---------------------------------------------------------------------------
def build_tradingview_url(ticker: str, market: str, exchange_hint: str = "") -> str:
    """建立一鍵跳轉 TradingView 超連結。"""
    if market == "HK":
        code_num = int(ticker.replace(".HK", ""))
        return f"https://www.tradingview.com/chart/?symbol=HKEX:{code_num}"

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
    rel_names = {0: "即月", 1: "下月", 2: "下下月", 3: "遠月"}
    options: List[Tuple[int, int, int, int]] = []  # (offset, year, month, dte)

    for offset in (1, 2, 0, 3):
        total_months = (ref_date.year * 12 + (ref_date.month - 1)) + offset
        yr = total_months // 12
        mo = (total_months % 12) + 1
        exp_dt = _hkex_monthly_expiry_date(yr, mo)
        dte = (exp_dt - ref_date).days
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
    """根據港股是否屬於 Top 30 期權白名單，生成對應的輕微價外 Call 參考位或操作提示。"""
    if ticker not in HK_TOP30_OPTIONS_WHITELIST:
        return HKOptionGuidance(in_whitelist=False)

    step = _hkex_strike_step(close_price)
    strike_low = _round_hkex_strike(close_price * 1.02, close_price)
    strike_high = _round_hkex_strike(close_price * 1.06, close_price)

    # 確保輕微價外下界嚴格高於收市價
    if strike_low <= close_price:
        strike_low = round((math.floor(close_price / step) + 1) * step, 2)
    if strike_high < strike_low:
        strike_high = strike_low

    expiry_label, dte = _suggest_hkex_expiry_month(ref_date)
    return HKOptionGuidance(
        in_whitelist=True,
        strike_low=strike_low,
        strike_high=strike_high,
        expiry_label=expiry_label,
        dte=dte,
    )


# ---------------------------------------------------------------------------
# US Options Analytics & Unusual Call Radar (US Market Only)
# ---------------------------------------------------------------------------
UNUSUAL_MIN_VOL_OI = 1.5
UNUSUAL_MIN_NOTIONAL_USD = 100_000.0
SMALL_OTM_MIN_MONEYNESS = 1.02
SMALL_OTM_MAX_MONEYNESS = 1.08
SMALL_OTM_PUT_MIN_MONEYNESS = 0.92
SMALL_OTM_PUT_MAX_MONEYNESS = 0.98
SMALL_OTM_MIN_DTE = 14
SMALL_OTM_MAX_DTE = 35
SMALL_OTM_MAX_PRICE_USD = 3.50
SMALL_OTM_MIN_VOLUME = 500
SMALL_OTM_MIN_VOL_OI = 2.0
SMALL_OTM_MIN_NOTIONAL_USD = 50_000.0
US_RADAR_TOP_N = 5
US_RADAR_MAX_WORKERS = 6
US_RADAR_TIME_BUDGET_SEC = 115.0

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

    target_exps: List[Tuple[str, int]] = []
    for exp_str in expirations:
        try:
            exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        dte = (exp_date - ref_date).days
        if min_dte <= dte <= max_dte:
            target_exps.append((exp_str, dte))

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
) -> Optional[UnusualCallContract]:
    """
    從多組 Call 期權鏈中挑出符合機構大單標準且估算成交總金額最大的一張合約。
    若提供 spot_price，將自動排除拆股遺留的異常行使價及深度價內套利單（保留正股價 0.75x ~ 1.50x 區間與標準合約）。
    """
    best: Optional[UnusualCallContract] = None

    for exp_str, dte, calls_df in chains:
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(calls_df.columns):
            continue

        df = calls_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce")
        df["vol_num"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0.0)

        mask = (
            (df["strike_num"] > 0)
            & (df["last_num"] > 0)
            & (df["vol_num"] > 0)
            & (df["oi_num"] > 0)
        )
        if spot_price is not None and spot_price > 0:
            mask = mask & (df["strike_num"] >= spot_price * 0.75) & (df["strike_num"] <= spot_price * 1.50)

        valid = df[mask]
        if valid.empty:
            continue

        valid = valid.copy()
        valid["vol_oi"] = valid["vol_num"] / valid["oi_num"]
        valid["notional"] = valid["vol_num"] * valid["last_num"] * 100.0

        hits = valid[
            (valid["vol_oi"] >= min_vol_oi)
            & (valid["notional"] >= min_notional)
        ]
        if hits.empty:
            continue

        top_row = hits.sort_values(by="notional", ascending=False).iloc[0]
        cand = UnusualCallContract(
            expiry=exp_str,
            strike=float(top_row["strike_num"]),
            last_price=float(top_row["last_num"]),
            volume=int(round(float(top_row["vol_num"]))),
            open_interest=int(round(float(top_row["oi_num"]))),
            vol_oi_ratio=float(top_row["vol_oi"]),
            est_notional=float(top_row["notional"]),
            dte=dte,
        )
        if best is None or cand.est_notional > best.est_notional:
            best = cand

    return best


def _find_swing_itm_call(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    min_dte: int = 21,
    max_dte: int = 45,
) -> Optional[SwingCallSuggestion]:
    """
    從 21–45 天到期的 Call 期權鏈中挑出 1 張適合波段跟進的微價內（Slightly ITM）Call 合約。
    目標行使價約為正股收市價的 96.5%（微價內 2%–5%），到期天數偏好約 30–35 天，並優先兼顧有效 IV 與流動性。
    """
    if spot_price <= 0:
        return None

    rows: List[Tuple[float, SwingCallSuggestion]] = []
    fallback_rows: List[Tuple[float, SwingCallSuggestion]] = []

    for exp_str, dte, calls_df in chains:
        if not (min_dte <= dte <= max_dte):
            continue
        if not {"strike", "lastPrice"}.issubset(calls_df.columns):
            continue

        df = calls_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce")
        df["vol_num"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df.get("openInterest", 0), errors="coerce").fillna(0.0)
        df["iv_num"] = pd.to_numeric(df.get("impliedVolatility", np.nan), errors="coerce")

        # 篩選微價內（strike < spot_price）且具合法報價之合約
        itm = df[
            (df["strike_num"] > 0)
            & (df["strike_num"] < spot_price)
            & (df["last_num"] > 0)
        ]
        if itm.empty:
            continue

        # 優先範圍：微價內（正股價 88% ~ 99.9%）
        near_itm = itm[itm["strike_num"] >= spot_price * 0.88]
        pool = near_itm if not near_itm.empty else itm

        for _, row in pool.iterrows():
            strike = float(row["strike_num"])
            last_price = float(row["last_num"])
            vol = float(row["vol_num"])
            oi = float(row["oi_num"])
            iv_raw = float(row["iv_num"]) if pd.notna(row["iv_num"]) else float("nan")
            iv_pct = (iv_raw * 100.0) if (not np.isnan(iv_raw) and iv_raw > 0.01) else None

            # 評分越低越理想：微價內約 3.5%（strike / spot ≈ 0.965），到期日貼近 33 天，強烈偏好具完整 IV 報價
            strike_dev = abs((strike / spot_price) - 0.965) * 100.0
            dte_dev = abs(dte - 33) * 0.08
            iv_penalty = 0.0 if iv_pct is not None else 25.0
            score = strike_dev + dte_dev + iv_penalty

            suggestion = SwingCallSuggestion(
                expiry=exp_str,
                strike=strike,
                last_price=last_price,
                iv_pct=iv_pct,
                dte=dte,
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


def _find_top_small_otm_option(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    side: str = "CALL",
) -> Optional[UnusualCallContract]:
    """
    小資金高爆發輕微價外 OTM 異動榜專用篩選器（支援 CALL 與 PUT 雙向）：
    - CALL 輕微價外：1.02 <= strike / spot_price <= 1.08（現價上方 2%–8%）
    - PUT  輕微價外：0.92 <= strike / spot_price <= 0.98（現價下方 2%–8%）
    - 到期日 DTE：14 至 35 天
    - 單張合約成本上限：lastPrice 或 ask <= $3.50（每張 <= $350 美元）
    - 活躍度底線：Volume >= 500 張、Vol/OI >= 2.0 倍、估算成交額 >= $50,000
    - 同一隻股票若有多張符合，取成交量（Volume 張數）最大的一張作為代表。
    """
    if spot_price <= 0:
        return None

    is_call = side.upper() == "CALL"
    min_m = SMALL_OTM_MIN_MONEYNESS if is_call else SMALL_OTM_PUT_MIN_MONEYNESS
    max_m = SMALL_OTM_MAX_MONEYNESS if is_call else SMALL_OTM_PUT_MAX_MONEYNESS

    best: Optional[UnusualCallContract] = None

    for exp_str, dte, opt_df in chains:
        if opt_df is None or opt_df.empty or not (SMALL_OTM_MIN_DTE <= dte <= SMALL_OTM_MAX_DTE):
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(opt_df.columns):
            continue

        df = opt_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce").fillna(0.0)
        df["ask_num"] = pd.to_numeric(df.get("ask", 0.0), errors="coerce").fillna(0.0)
        df["vol_num"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0.0)

        # 報價基準：優先用有效 lastPrice，否則退回有效 ask
        df["unit_price"] = np.where(df["last_num"] > 0, df["last_num"], df["ask_num"])
        df["moneyness"] = df["strike_num"] / spot_price

        price_ok = (
            ((df["last_num"] > 0) & (df["last_num"] <= SMALL_OTM_MAX_PRICE_USD))
            | ((df["ask_num"] > 0) & (df["ask_num"] <= SMALL_OTM_MAX_PRICE_USD))
        )

        valid = df[
            (df["strike_num"] > 0)
            & (df["unit_price"] > 0)
            & price_ok
            & (df["moneyness"] >= min_m)
            & (df["moneyness"] <= max_m)
            & (df["vol_num"] >= SMALL_OTM_MIN_VOLUME)
            & (df["oi_num"] > 0)
        ]
        if valid.empty:
            continue

        valid = valid.copy()
        valid["vol_oi"] = valid["vol_num"] / valid["oi_num"]
        valid["notional"] = valid["vol_num"] * valid["unit_price"] * 100.0

        hits = valid[
            (valid["vol_oi"] >= SMALL_OTM_MIN_VOL_OI)
            & (valid["notional"] >= SMALL_OTM_MIN_NOTIONAL_USD)
        ]
        if hits.empty:
            continue

        # 按成交張數由高至低（同張數則比估算成交額）
        top_row = hits.sort_values(by=["vol_num", "notional"], ascending=[False, False]).iloc[0]
        display_price = (
            float(top_row["last_num"])
            if (float(top_row["last_num"]) > 0 and float(top_row["last_num"]) <= SMALL_OTM_MAX_PRICE_USD)
            else float(top_row["ask_num"])
        )
        cand = UnusualCallContract(
            expiry=exp_str,
            strike=float(top_row["strike_num"]),
            last_price=display_price,
            volume=int(round(float(top_row["vol_num"]))),
            open_interest=int(round(float(top_row["oi_num"]))),
            vol_oi_ratio=float(top_row["vol_oi"]),
            est_notional=float(top_row["notional"]),
            dte=dte,
        )
        if best is None or (cand.volume, cand.est_notional) > (best.volume, best.est_notional):
            best = cand

    return best


def _find_top_small_otm_call(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
) -> Optional[UnusualCallContract]:
    """向下相容包裝：雷達三（小資金高爆發 OTM Call 異動榜）。"""
    return _find_top_small_otm_option(chains, spot_price, side="CALL")


def _find_top_small_otm_put(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
) -> Optional[UnusualCallContract]:
    """雷達四（小資金高爆發 OTM Put 異動榜）。"""
    return _find_top_small_otm_option(chains, spot_price, side="PUT")


def _extract_side_unusual_blocks(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    side: str,
    limit: int = 3,
    min_vol_oi: float = UNUSUAL_MIN_VOL_OI,
    min_notional: float = UNUSUAL_MIN_NOTIONAL_USD,
) -> List[Dict[str, object]]:
    """從 Call 或 Put 期權鏈中擷取最多 limit 筆機構大單異動合約（供戰情室網站使用）。"""
    rows: List[Dict[str, object]] = []
    for exp_str, dte, opt_df in chains:
        if opt_df is None or opt_df.empty:
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(opt_df.columns):
            continue

        df = opt_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce")
        df["vol_num"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0.0)
        df["iv_num"] = pd.to_numeric(df.get("impliedVolatility", np.nan), errors="coerce")

        mask = (
            (df["strike_num"] > 0)
            & (df["last_num"] > 0)
            & (df["vol_num"] > 0)
            & (df["oi_num"] > 0)
        )
        if spot_price > 0:
            mask = mask & (df["strike_num"] >= spot_price * 0.75) & (df["strike_num"] <= spot_price * 1.50)

        valid = df[mask]
        if valid.empty:
            continue

        valid = valid.copy()
        valid["vol_oi"] = valid["vol_num"] / valid["oi_num"]
        valid["notional"] = valid["vol_num"] * valid["last_num"] * 100.0
        hits = valid[(valid["vol_oi"] >= min_vol_oi) & (valid["notional"] >= min_notional)]
        if hits.empty:
            continue

        for _, r in hits.sort_values(by="notional", ascending=False).head(limit).iterrows():
            iv_raw = float(r["iv_num"]) if pd.notna(r["iv_num"]) else float("nan")
            iv_pct = round(iv_raw * 100.0, 1) if (not np.isnan(iv_raw) and iv_raw > 0.01) else None
            strike = float(r["strike_num"])
            rows.append(
                {
                    "side": side,
                    "expiry": exp_str,
                    "dte": dte,
                    "strike": round(strike, 2),
                    "lastPrice": round(float(r["last_num"]), 2),
                    "volume": int(round(float(r["vol_num"]))),
                    "openInterest": int(round(float(r["oi_num"]))),
                    "volOiRatio": round(float(r["vol_oi"]), 2),
                    "estNotional": round(float(r["notional"]), 0),
                    "ivPct": iv_pct,
                    "otmPct": round(((strike / spot_price) - 1.0) * 100.0, 2) if spot_price > 0 else 0.0,
                }
            )

    rows.sort(key=lambda x: float(x["estNotional"]), reverse=True)
    return rows[:limit]


def _find_swing_itm_put(
    chains: List[Tuple[str, int, pd.DataFrame]],
    spot_price: float,
    min_dte: int = 21,
    max_dte: int = 45,
) -> Optional[Dict[str, object]]:
    """從 21–45 天 Put 期權鏈挑出 1 張微價內（strike ≈ spot * 1.035）波段 Put 參考合約。"""
    if spot_price <= 0:
        return None
    rows: List[Tuple[float, Dict[str, object]]] = []
    fallback: List[Tuple[float, Dict[str, object]]] = []

    for exp_str, dte, puts_df in chains:
        if puts_df is None or puts_df.empty or not (min_dte <= dte <= max_dte):
            continue
        if not {"strike", "lastPrice"}.issubset(puts_df.columns):
            continue

        df = puts_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce")
        df["vol_num"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df.get("openInterest", 0), errors="coerce").fillna(0.0)
        df["iv_num"] = pd.to_numeric(df.get("impliedVolatility", np.nan), errors="coerce")

        itm = df[(df["strike_num"] > spot_price) & (df["last_num"] > 0)]
        if itm.empty:
            continue
        near = itm[itm["strike_num"] <= spot_price * 1.12]
        pool = near if not near.empty else itm

        for _, r in pool.iterrows():
            strike = float(r["strike_num"])
            last_price = float(r["last_num"])
            vol = float(r["vol_num"])
            oi = float(r["oi_num"])
            iv_raw = float(r["iv_num"]) if pd.notna(r["iv_num"]) else float("nan")
            iv_pct = round(iv_raw * 100.0, 1) if (not np.isnan(iv_raw) and iv_raw > 0.01) else None
            score = abs((strike / spot_price) - 1.035) * 100.0 + abs(dte - 33) * 0.08 + (0.0 if iv_pct else 25.0)
            entry = {
                "side": "PUT",
                "expiry": exp_str,
                "dte": dte,
                "strike": round(strike, 2),
                "lastPrice": round(last_price, 2),
                "ivPct": iv_pct,
                "breakeven": round(strike - last_price, 2),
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
) -> List[Dict[str, object]]:
    """擷取小資金輕微價外 OTM 合約（14–35 DTE、2%–8% OTM、單價 <= $3.50；優先嚴格異動，若無則附最活躍可負擔合約）。"""
    if spot_price <= 0:
        return []
    strict_rows: List[Dict[str, object]] = []
    affordable_rows: List[Dict[str, object]] = []

    for exp_str, dte, opt_df in chains:
        if opt_df is None or opt_df.empty or not (SMALL_OTM_MIN_DTE <= dte <= SMALL_OTM_MAX_DTE):
            continue
        required = {"strike", "lastPrice", "volume", "openInterest"}
        if not required.issubset(opt_df.columns):
            continue

        df = opt_df.copy()
        if "contractSize" in df.columns:
            df = df[df["contractSize"].astype(str).str.upper() == "REGULAR"]
            if df.empty:
                continue

        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce")
        df["last_num"] = pd.to_numeric(df["lastPrice"], errors="coerce").fillna(0.0)
        df["ask_num"] = pd.to_numeric(df.get("ask", 0.0), errors="coerce").fillna(0.0)
        df["vol_num"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["oi_num"] = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0.0)
        df["iv_num"] = pd.to_numeric(df.get("impliedVolatility", np.nan), errors="coerce")
        df["unit_price"] = np.where(df["last_num"] > 0, df["last_num"], df["ask_num"])
        df["moneyness"] = df["strike_num"] / spot_price

        if side == "CALL":
            m_ok = (df["moneyness"] >= SMALL_OTM_MIN_MONEYNESS) & (df["moneyness"] <= SMALL_OTM_MAX_MONEYNESS)
        else:
            m_ok = (df["moneyness"] <= (1.0 - 0.02)) & (df["moneyness"] >= (1.0 - 0.08))

        price_ok = (
            ((df["last_num"] > 0) & (df["last_num"] <= SMALL_OTM_MAX_PRICE_USD))
            | ((df["ask_num"] > 0) & (df["ask_num"] <= SMALL_OTM_MAX_PRICE_USD))
        )

        valid = df[(df["strike_num"] > 0) & (df["unit_price"] > 0) & price_ok & m_ok & (df["vol_num"] >= 20)]
        if valid.empty:
            continue

        for _, r in valid.iterrows():
            vol = float(r["vol_num"])
            oi = float(r["oi_num"])
            unit_p = float(r["last_num"]) if (0 < float(r["last_num"]) <= SMALL_OTM_MAX_PRICE_USD) else float(r["ask_num"])
            if unit_p <= 0 or unit_p > SMALL_OTM_MAX_PRICE_USD:
                continue
            vol_oi = (vol / oi) if oi > 0 else 0.0
            notional = vol * unit_p * 100.0
            iv_raw = float(r["iv_num"]) if pd.notna(r["iv_num"]) else float("nan")
            iv_pct = round(iv_raw * 100.0, 1) if (not np.isnan(iv_raw) and iv_raw > 0.01) else None
            is_strict = (vol >= SMALL_OTM_MIN_VOLUME) and (vol_oi >= SMALL_OTM_MIN_VOL_OI) and (notional >= SMALL_OTM_MIN_NOTIONAL_USD)
            entry = {
                "side": side,
                "expiry": exp_str,
                "dte": dte,
                "strike": round(float(r["strike_num"]), 2),
                "lastPrice": round(unit_p, 2),
                "contractCost": round(unit_p * 100.0, 0),
                "volume": int(round(vol)),
                "openInterest": int(round(oi)),
                "volOiRatio": round(vol_oi, 2),
                "estNotional": round(notional, 0),
                "ivPct": iv_pct,
                "strictBurst": is_strict,
            }
            if is_strict:
                strict_rows.append(entry)
            else:
                affordable_rows.append(entry)

    strict_rows.sort(key=lambda x: (int(x["volume"]), float(x["estNotional"])), reverse=True)
    if strict_rows:
        return strict_rows[:limit]
    affordable_rows.sort(key=lambda x: (int(x["volume"]), float(x["volOiRatio"])), reverse=True)
    return affordable_rows[:limit]


def _build_ticker_dashboard_profile(
    ticker: str,
    name: str,
    tv_url: str,
    df: pd.DataFrame,
    full_chains: List[Tuple[str, int, pd.DataFrame, pd.DataFrame]],
    is_five_dim: bool = False,
) -> Optional[Dict[str, object]]:
    """整合單隻美股的正股技術面與 Call/Put 期權戰情剖析（供靜態網站查詢）。"""
    if df is None or len(df) < 21:
        return None

    close_s = df["Close"].astype(float)
    vol_s = df["Volume"].astype(float)
    close_t = float(close_s.iloc[-1])
    close_prev = float(close_s.iloc[-2])
    vol_t = float(vol_s.iloc[-1])
    prev_20_vol = float(vol_s.iloc[-21:-1].mean())
    if close_prev <= 0 or prev_20_vol <= 0:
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

    call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
    put_chains = [(e, d, p) for e, d, _, p in full_chains if not p.empty]

    # 統計總體 Call / Put 成交量與估算資金流
    total_call_vol = 0.0
    total_put_vol = 0.0
    total_call_notional = 0.0
    total_put_notional = 0.0
    for _, _, cdf in call_chains:
        if {"volume", "lastPrice"}.issubset(cdf.columns):
            v = pd.to_numeric(cdf["volume"], errors="coerce").fillna(0.0)
            p = pd.to_numeric(cdf["lastPrice"], errors="coerce").fillna(0.0)
            total_call_vol += float(v.sum())
            total_call_notional += float((v * p * 100.0).sum())
    for _, _, pdf in put_chains:
        if {"volume", "lastPrice"}.issubset(pdf.columns):
            v = pd.to_numeric(pdf["volume"], errors="coerce").fillna(0.0)
            p = pd.to_numeric(pdf["lastPrice"], errors="coerce").fillna(0.0)
            total_put_vol += float(v.sum())
            total_put_notional += float((v * p * 100.0).sum())

    pc_vol_ratio = round(total_put_vol / total_call_vol, 2) if total_call_vol > 0 else None
    total_flow = total_call_notional + total_put_notional
    call_flow_pct = round((total_call_notional / total_flow) * 100.0, 1) if total_flow > 0 else 50.0
    if call_flow_pct >= 60.0:
        sentiment = "偏多"
    elif call_flow_pct <= 40.0:
        sentiment = "偏空"
    else:
        sentiment = "中性"

    unusual_calls = _extract_side_unusual_blocks(call_chains, close_t, "CALL", limit=3)
    unusual_puts = _extract_side_unusual_blocks(put_chains, close_t, "PUT", limit=3)
    swing_call_obj = _find_swing_itm_call(call_chains, close_t, min_dte=21, max_dte=45)
    swing_call = (
        {
            "side": "CALL",
            "expiry": swing_call_obj.expiry,
            "dte": swing_call_obj.dte,
            "strike": round(swing_call_obj.strike, 2),
            "lastPrice": round(swing_call_obj.last_price, 2),
            "ivPct": round(swing_call_obj.iv_pct, 1) if swing_call_obj.iv_pct is not None else None,
            "breakeven": round(swing_call_obj.strike + swing_call_obj.last_price, 2),
        }
        if swing_call_obj is not None
        else None
    )
    swing_put = _find_swing_itm_put(put_chains, close_t, min_dte=21, max_dte=45)
    small_otm_calls = _extract_small_otm_picks(call_chains, close_t, "CALL", limit=2)
    small_otm_puts = _extract_small_otm_picks(put_chains, close_t, "PUT", limit=2)

    # 綜合爆發評分（0–100，類似運動分析站的綜合戰力指標）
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
    if unusual_calls:
        top_c = unusual_calls[0]
        score += 12
        if float(top_c["estNotional"]) >= 1_000_000:
            score += 6
        if float(top_c["volOiRatio"]) >= 3.0:
            score += 5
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
        "unusualCalls": unusual_calls,
        "unusualPuts": unusual_puts,
        "swingCall": swing_call,
        "swingPut": swing_put,
        "smallOtmCalls": small_otm_calls,
        "smallOtmPuts": small_otm_puts,
    }


def export_us_dashboard_snapshot(
    trade_date: str,
    scanned_count: int,
    prefiltered_count: int,
    part1_candidates: List[StockCandidate],
    radar2_items: List[UnusualCallRadarItem],
    radar3_items: List[UnusualCallRadarItem],
    radar4_put_items: List[UnusualCallRadarItem],
    ticker_profiles: Dict[str, Dict[str, object]],
) -> None:
    """輸出美股戰情室靜態網站數據檔（同時寫入 JSON 與 JS，支援 GitHub Pages 及本機雙擊開啟）。"""
    # 整理 Put 機構大單異動榜（Top 10）供網站切頁瀏覽
    put_blocks_board: List[Dict[str, object]] = []
    for prof in ticker_profiles.values():
        u_puts = prof.get("unusualPuts") or []
        if u_puts:
            top_p = u_puts[0]
            put_blocks_board.append(
                {
                    "ticker": prof["ticker"],
                    "name": prof["name"],
                    "close": prof["close"],
                    "pctChange": prof["pctChange"],
                    "burstScore": prof["burstScore"],
                    "tvUrl": prof["tvUrl"],
                    "contract": top_p,
                }
            )
    put_blocks_board.sort(key=lambda x: float(x["contract"]["estNotional"]), reverse=True)

    payload = {
        "meta": {
            "market": "US",
            "tradeDate": trade_date,
            "generatedAtHKT": datetime.now(HKT).strftime("%Y-%m-%d %H:%M HKT"),
            "scannedCount": scanned_count,
            "activePrefilteredCount": prefiltered_count,
            "analyzedTickerCount": len(ticker_profiles),
        },
        "radar1": [
            {
                "ticker": s.display_code,
                "name": s.name,
                "close": round(s.close, 2),
                "pctChange": round(s.pct_change, 2),
                "volRatio": round(s.vol_ratio, 2),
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
        "smallOtmPutRadar": [
            {
                "ticker": item.display_code,
                "name": item.name,
                "close": round(item.close, 2),
                "pctChange": round(item.pct_change, 2),
                "volRatio": round(item.vol_ratio, 2),
                "tvUrl": item.tv_url,
                "burstScore": ticker_profiles.get(item.display_code, {}).get("burstScore", 65),
                "contract": asdict(item.contract),
            }
            for item in radar4_put_items
        ],
        "putRadar": put_blocks_board[:10],
        "tickers": ticker_profiles,
    }

    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base_dir, "docs", "data")
    os.makedirs(data_dir, exist_ok=True)

    json_path = os.path.join(data_dir, "us_options_data.json")
    js_path = os.path.join(data_dir, "us_options_data.js")

    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with open(json_path, "w", encoding="utf-8") as f:
        f.write(json_str)
    with open(js_path, "w", encoding="utf-8") as f:
        f.write("window.__OPTIONS_DASHBOARD_DATA__ = ")
        f.write(json_str)
        f.write(";\n")

    logger.info(
        "已輸出期權戰情室網站數據：%s（收錄 %d 隻美股完整 Call/Put 剖析）",
        json_path,
        len(ticker_profiles),
    )


def enrich_us_breakout_options(
    candidates: List[StockCandidate],
    ref_date: date,
) -> Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]]:
    """
    為第一部分（五維量價共振）美股中選股補充 7–60 天 Call 大單資訊及 21–45 天微價內波段 Call 建議。
    同時回傳已抓取的 Call+Put 完整期權鏈字典供雷達三與戰情室網站複用，避免重複請求 Yahoo Finance。
    """
    fetched_chains: Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]] = {}
    if not candidates:
        return fetched_chains

    logger.info("正在為 %d 隻五維共振美股抓取 7–60 天 Call/Put 期權鏈...", len(candidates))
    for idx, stock in enumerate(candidates):
        if idx > 0:
            time.sleep(random.uniform(0.15, 0.30))
        full_chains = _fetch_option_chains_in_window(stock.ticker, ref_date, min_dte=7, max_dte=60)
        if not full_chains:
            continue
        fetched_chains[stock.ticker] = full_chains
        call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
        stock.unusual_call = _find_top_unusual_call(call_chains, spot_price=stock.close)
        stock.swing_call = _find_swing_itm_call(call_chains, stock.close, min_dte=21, max_dte=45)

    return fetched_chains


def run_us_unusual_call_radar(
    data_map: Dict[str, pd.DataFrame],
    universe: Dict[str, Tuple[str, str]],
    exclude_tickers: set[str],
    latest_date: Optional[pd.Timestamp],
    ref_date: date,
    part1_candidates: Optional[List[StockCandidate]] = None,
    part1_chains: Optional[Dict[str, List[Tuple[str, int, pd.DataFrame, pd.DataFrame]]]] = None,
) -> Tuple[List[UnusualCallRadarItem], List[UnusualCallRadarItem], List[UnusualCallRadarItem], int, int, Dict[str, Dict[str, object]]]:
    """
    同時驅動美股雷達二、雷達三、雷達四與戰情室網站 Call/Put 個股資料庫（單次抓取期權鏈、零額外請求）：
    - 雷達二（機構大額資金異動 Top 5）：看漲活躍股（排除雷達一），7–45 天 Call，Vol/OI >= 1.5 倍且成交額 >= $100,000，按成交額排序。
    - 雷達三（小資金高爆發 OTM Call 異動榜 Top 5）：14–35 天輕微價外 Call（現價 +2% 至 +8%），單價 <= $3.50，Volume >= 500、Vol/OI >= 2.0、成交額 >= $50,000，按成交張數排序。
    - 雷達四（小資金高爆發 OTM Put  異動榜 Top 5）：14–35 天輕微價外 Put（現價 -2% 至 -8%），單價 <= $3.50，Volume >= 500、Vol/OI >= 2.0、成交額 >= $50,000，按成交張數排序。
    - 戰情室資料庫：自動涵蓋所有多空活躍股＋核心熱門美股／ETF（SPY, QQQ, NVDA, TSLA 等）之 Call/Put 剖析。
    """
    # tuple: (activity_score, ticker, close_t, pct_change, vol_ratio, is_bull_active, is_bear_active)
    active_stocks: List[Tuple[float, str, float, float, float, bool, bool]] = []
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

        # 多空雙向活躍股初篩
        is_bull_active = (pct_change >= 1.5) or (vol_ratio >= 1.1 and close_t > open_t)
        is_bear_active = (pct_change <= -1.5) or (vol_ratio >= 1.1 and close_t < open_t)
        if is_bull_active or is_bear_active:
            activity_score = abs(pct_change) + max(vol_ratio - 1.0, 0.0) * 4.0
            active_stocks.append((activity_score, ticker, close_t, pct_change, vol_ratio, is_bull_active, is_bear_active))
            active_set.add(ticker)

    core_set = set(US_CORE_DASHBOARD_TICKERS)
    active_stocks.sort(key=lambda item: (1 if item[1] in core_set else 0, item[0]), reverse=True)
    prefiltered_count = len(active_stocks)

    # 補充核心必收熱門股／ETF（優先排隊確保熱門標的穩定收錄）
    extra_core_items: List[Tuple[float, str, float, float, float, bool, bool]] = []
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
        if close_prev <= 0 or prev_20_vol_avg <= 0:
            continue
        pct_change = ((close_t - close_prev) / close_prev) * 100.0
        vol_ratio = vol_t / prev_20_vol_avg
        extra_core_items.append((-1.0, core_t, close_t, pct_change, vol_ratio, False, False))

    scan_queue = extra_core_items + active_stocks
    logger.info(
        "【雷達二／三／四】前置初篩完成：%d 隻多空活躍美股（另附 %d 隻核心熱門股），開始深度掃描 7–45 天 Call/Put 期權鏈...",
        prefiltered_count,
        len(extra_core_items),
    )

    radar_start = time.monotonic()
    radar2_raw: List[Tuple[str, float, float, float, UnusualCallContract]] = []
    radar3_raw: List[Tuple[str, float, float, float, UnusualCallContract]] = []
    radar4_put_raw: List[Tuple[str, float, float, float, UnusualCallContract]] = []
    ticker_profiles: Dict[str, Dict[str, object]] = {}
    scanned_count = 0

    # 先處理雷達一已抓好的期權鏈（零額外網路請求）
    if part1_candidates and part1_chains:
        for stock in part1_candidates:
            full_chains = part1_chains.get(stock.ticker)
            if not full_chains:
                continue
            call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
            put_chains = [(e, d, p) for e, d, _, p in full_chains if not p.empty]
            small_otm = _find_top_small_otm_call(call_chains, spot_price=stock.close)
            if small_otm is not None:
                radar3_raw.append((stock.ticker, stock.close, stock.pct_change, stock.vol_ratio, small_otm))
            small_otm_p = _find_top_small_otm_put(put_chains, spot_price=stock.close)
            if small_otm_p is not None:
                radar4_put_raw.append((stock.ticker, stock.close, stock.pct_change, stock.vol_ratio, small_otm_p))
            df = data_map.get(stock.ticker)
            if df is not None:
                prof = _build_ticker_dashboard_profile(
                    stock.ticker, stock.name, stock.tv_url, df, full_chains, is_five_dim=True
                )
                if prof:
                    ticker_profiles[str(prof["ticker"])] = prof

    def _scan_one(
        item: Tuple[float, str, float, float, float, bool, bool],
    ) -> Optional[
        Tuple[
            str,
            float,
            float,
            float,
            Optional[UnusualCallContract],
            Optional[UnusualCallContract],
            Optional[UnusualCallContract],
            Optional[Dict[str, object]],
        ]
    ]:
        _, ticker, close_t, pct_change, vol_ratio, is_bull_active, is_bear_active = item
        if time.monotonic() - radar_start > US_RADAR_TIME_BUDGET_SEC:
            return None
        time.sleep(random.uniform(0.05, 0.14))
        full_chains = _fetch_option_chains_in_window(ticker, ref_date, min_dte=7, max_dte=45)
        if not full_chains:
            return None

        call_chains = [(e, d, c) for e, d, c, _ in full_chains if not c.empty]
        put_chains = [(e, d, p) for e, d, _, p in full_chains if not p.empty]

        top_big = _find_top_unusual_call(call_chains, spot_price=close_t) if is_bull_active else None
        top_small_otm_call = _find_top_small_otm_call(call_chains, spot_price=close_t) if is_bull_active else None
        # Put 輕微價外雷達：涵蓋下跌活躍股及所有掃描到的高異動標的（不含核心 ETF 重複干擾則依股票自然排序）
        top_small_otm_put = _find_top_small_otm_put(put_chains, spot_price=close_t) if (is_bear_active or is_bull_active) else None

        fallback_name, exchange_hint = universe.get(
            ticker, US_CORE_TICKER_NAMES.get(ticker, (ticker, ""))
        )
        tv_url = build_tradingview_url(ticker, "US", exchange_hint)
        df = data_map.get(ticker)
        profile = (
            _build_ticker_dashboard_profile(ticker, fallback_name, tv_url, df, full_chains, is_five_dim=False)
            if df is not None
            else None
        )
        return ticker, close_t, pct_change, vol_ratio, top_big, top_small_otm_call, top_small_otm_put, profile

    if scan_queue:
        with ThreadPoolExecutor(max_workers=US_RADAR_MAX_WORKERS) as executor:
            futures = [executor.submit(_scan_one, item) for item in scan_queue]
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    scanned_count += 1
                    if res is not None:
                        ticker, close_t, pct_change, vol_ratio, top_big, top_small_c, top_small_p, profile = res
                        if top_big is not None:
                            radar2_raw.append((ticker, close_t, pct_change, vol_ratio, top_big))
                        if top_small_c is not None:
                            radar3_raw.append((ticker, close_t, pct_change, vol_ratio, top_small_c))
                        if top_small_p is not None:
                            radar4_put_raw.append((ticker, close_t, pct_change, vol_ratio, top_small_p))
                        if profile is not None:
                            ticker_profiles[str(profile["ticker"])] = profile
                except Exception as exc:
                    logger.debug("期權雷達掃描單股時發生非致命錯誤：%s", exc)

    radar_elapsed = time.monotonic() - radar_start

    # 雷達二：按估算成交總金額由高至低取 Top 5
    radar2_raw.sort(key=lambda item: item[4].est_notional, reverse=True)
    radar2_top_raw = radar2_raw[:US_RADAR_TOP_N]

    # 雷達三（Call OTM）：按成交量（Volume 張數）由高至低取 Top 5
    radar3_raw.sort(key=lambda item: (item[4].volume, item[4].est_notional), reverse=True)
    radar3_top_raw = radar3_raw[:US_RADAR_TOP_N]

    # 雷達四（Put OTM）：按成交量（Volume 張數）由高至低取 Top 5
    radar4_put_raw.sort(key=lambda item: (item[4].volume, item[4].est_notional), reverse=True)
    radar4_top_raw = radar4_put_raw[:US_RADAR_TOP_N]

    logger.info(
        "【雷達二／三／四】深度期權掃描完成：耗時 %.1f 秒｜雷達二 %d 隻｜小資OTM Call %d 隻｜小資OTM Put %d 隻｜網站收錄 %d 隻。",
        radar_elapsed,
        len(radar2_raw),
        len(radar3_raw),
        len(radar4_put_raw),
        len(ticker_profiles),
    )

    # 僅針對最終上榜標的補齊公司名稱與 TradingView 交易所前綴（同步回寫至戰情室資料庫）
    meta_cache: Dict[str, Tuple[str, str]] = {}

    def _to_radar_items(
        raw_list: List[Tuple[str, float, float, float, UnusualCallContract]],
    ) -> List[UnusualCallRadarItem]:
        items: List[UnusualCallRadarItem] = []
        for ticker, close_t, pct_change, vol_ratio, contract in raw_list:
            if ticker not in meta_cache:
                fallback_name, exchange_hint = universe.get(ticker, (ticker, ""))
                meta_cache[ticker] = enrich_candidate_metadata(ticker, "US", fallback_name, exchange_hint)
            name, tv_url = meta_cache[ticker]
            disp = ticker.replace("-", ".")
            if disp in ticker_profiles:
                ticker_profiles[disp]["name"] = name
                ticker_profiles[disp]["tvUrl"] = tv_url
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
        _to_radar_items(radar4_top_raw),
        prefiltered_count,
        scanned_count,
        ticker_profiles,
    )


def run_screen(
    market: str,
    batch_size: int = 50,
    delay: float = 1.2,
) -> Tuple[
    List[StockCandidate],
    int,
    str,
    List[UnusualCallRadarItem],
    List[UnusualCallRadarItem],
    List[UnusualCallRadarItem],
    int,
]:
    """
    執行指定市場的選股掃描。
    - HK：五維量價共振 + 港交所 Top 30 高流動性期權白名單輕微價外參考位。
    - US：四雷達系統（五維共振 + 機構大單 + 小資 OTM Call + 小資 OTM Put）+ 自動輸出戰情室網站數據檔。
    """
    universe = get_hk_universe() if market == "HK" else get_us_universe()
    tickers = list(universe.keys())

    data_map = download_market_data(tickers, batch_size=batch_size, delay=delay)
    latest_date = _determine_latest_market_date(data_map)
    latest_date_str = latest_date.strftime("%Y-%m-%d") if latest_date is not None else datetime.now(HKT).strftime("%Y-%m-%d")
    ref_date = latest_date.date() if latest_date is not None else datetime.now(HKT if market == "HK" else timezone.utc).date()

    logger.info("基準最新交易日：%s，開始執行五維量價共振篩選...", latest_date_str)

    matches: List[StockCandidate] = []
    for ticker, df in data_map.items():
        # 過濾長期停牌或數據過時的股票
        if latest_date is not None and pd.Timestamp(df.index[-1]).normalize() < latest_date:
            continue

        result = check_five_dimensions(df)
        if result is None:
            continue

        close_t, pct_change, vol_ratio, trade_date_str = result
        fallback_name, exchange_hint = universe.get(ticker, (ticker, ""))
        name, tv_url = enrich_candidate_metadata(ticker, market, fallback_name, exchange_hint)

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
            )
        )

    # 按量比倍數由高至低排序，優先展示機構放量最顯著的突破股
    matches.sort(key=lambda item: item.vol_ratio, reverse=True)
    logger.info("五維篩選完成：共掃描 %d 隻有效股票，命中 %d 隻符合五維共振。", len(data_map), len(matches))

    # 港股模式：不執行美股期權鏈掃描，直接回傳含白名單輕微價外參考位之結果
    if market == "HK":
        return matches, len(data_map), latest_date_str, [], [], [], 0

    # 美股模式：啟動四雷達（五維共振 + 機構大單 + 小資 OTM Call + 小資 OTM Put）
    part1_chains = enrich_us_breakout_options(matches, ref_date=ref_date)

    exclude_tickers = {stock.ticker for stock in matches}
    radar2_items, radar3_items, radar4_put_items, radar_prefiltered, _, ticker_profiles = run_us_unusual_call_radar(
        data_map=data_map,
        universe=universe,
        exclude_tickers=exclude_tickers,
        latest_date=latest_date,
        ref_date=ref_date,
        part1_candidates=matches,
        part1_chains=part1_chains,
    )

    try:
        export_us_dashboard_snapshot(
            trade_date=latest_date_str,
            scanned_count=len(data_map),
            prefiltered_count=radar_prefiltered,
            part1_candidates=matches,
            radar2_items=radar2_items,
            radar3_items=radar3_items,
            radar4_put_items=radar4_put_items,
            ticker_profiles=ticker_profiles,
        )
    except Exception as exc:
        logger.warning("輸出戰情室網站數據檔時發生非致命錯誤：%s", exc)

    return matches, len(data_map), latest_date_str, radar2_items, radar3_items, radar4_put_items, radar_prefiltered


# ---------------------------------------------------------------------------
# Notification Formatting & Delivery (Telegram Bot API + Terminal Fallback)
# ---------------------------------------------------------------------------
def build_telegram_messages(
    market: str,
    candidates: List[StockCandidate],
    scanned_count: int,
    trade_date: str,
) -> List[str]:
    """將篩選結果格式化為清晰易讀的 Telegram HTML 訊息（自動處理 4096 字元分頁上限）。"""
    market_label = "🇭🇰 港股市場 (HK)" if market == "HK" else "🇺🇸 美股市場 (US)"
    currency = "HK$" if market == "HK" else "$"

    if not candidates:
        msg = (
            f"<b>📊 五維量價共振選股快報｜{market_label}</b>\n"
            f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
            f"🔍 掃描股數：{scanned_count} 隻\n\n"
            f"📭 <b>今日無符合共振條件股份</b>\n"
            f"<i>（系統運行正常，請繼續耐心等待高勝率共振訊號）</i>"
        )
        return [msg]

    header = (
        f"<b>🚀 五維量價共振選股快報｜{market_label}</b>\n"
        f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
        f"🔍 掃描股數：{scanned_count} 隻｜🎯 命中：<b>{len(candidates)} 隻</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    footer = (
        "\n<i>📌 策略：收市&gt;EMA50&gt;SMA200｜陽燭上升｜破20日高｜量比≥1.5x｜前3日VCP縮量</i>"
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

        block = (
            f"{idx}. <b>{html.escape(code_str)}</b> {html.escape(stock.name)}\n"
            f"   💰 收市價：<b>{currency}{stock.close:,.2f}</b> ｜ "
            f"📈 漲幅：<b>+{stock.pct_change:.2f}%</b>\n"
            f"   🔥 量比：<b>{stock.vol_ratio:.2f} 倍</b> ｜ "
            f"<a href=\"{html.escape(stock.tv_url, quote=True)}\">📊 TradingView 圖表</a>\n"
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
) -> str:
    """產生終端機易讀的純文字報告。"""
    market_label = "港股市場 (HK)" if market == "HK" else "美股市場 (US)"
    currency = "HK$" if market == "HK" else "$"

    lines = [
        "=" * 68,
        f"五維量價共振選股快報 | {market_label}",
        f"交易日期：{trade_date} | 掃描有效股數：{scanned_count} 隻 | 命中：{len(candidates)} 隻",
        "=" * 68,
    ]

    if not candidates:
        lines.append("今日無符合共振條件股份。")
    else:
        for idx, stock in enumerate(candidates, start=1):
            code_str = f"{stock.display_code}.HK" if market == "HK" else stock.display_code
            entry = (
                f"{idx:>2}. {code_str:<10} {stock.name}\n"
                f"    收市價：{currency}{stock.close:,.2f} | "
                f"漲幅：+{stock.pct_change:.2f}% | "
                f"量比：{stock.vol_ratio:.2f} 倍\n"
                f"    TradingView：{stock.tv_url}"
            )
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
            lines.append(entry)
    lines.append("=" * 68)
    return "\n".join(lines)


def build_us_dual_radar_telegram_messages(
    candidates: List[StockCandidate],
    radar_items: List[UnusualCallRadarItem],
    small_otm_items: List[UnusualCallRadarItem],
    small_otm_put_items: List[UnusualCallRadarItem],
    scanned_count: int,
    radar_prefiltered: int,
    trade_date: str,
) -> List[str]:
    """將美股四雷達（含小資金 Call/Put 輕微價外 OTM）結果格式化為清晰易讀的 Telegram HTML 訊息。"""
    header = (
        f"<b>🇺🇸 美股全維期權雷達快報 (US Quad Radar)</b>\n"
        f"📅 交易日期：<code>{html.escape(trade_date)}</code>\n"
        f"🔍 掃描股數：{scanned_count} 隻｜活躍初篩：{radar_prefiltered} 隻\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    footer = (
        "<i>📌 雷達一：五維量價共振＋Call大單與21–45天微價內Call\n"
        "📌 雷達二：機構大額Call（7–45天｜Vol/OI≥1.5x｜≥$100K）\n"
        "📌 雷達三/四：小資金輕微價外Call/Put（14–35天｜±2%~8%｜≤$3.5｜張數≥500｜Vol/OI≥2x）</i>"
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
                )
            else:
                unusual_line = "   ⚡ Call 大單：<i>暫無顯著期權大單異動</i>\n"

            if stock.swing_call is not None:
                sc = stock.swing_call
                iv_text = f"{sc.iv_pct:.1f}%" if sc.iv_pct is not None else "N/A"
                swing_line = (
                    f"   🎯 波段參考(21-45天微價內)：<b>{html.escape(sc.expiry)} {_format_strike(sc.strike)}C</b> ｜ "
                    f"報價 <b>${sc.last_price:,.2f}</b> ｜ IV <b>{iv_text}</b>\n"
                )
            else:
                swing_line = "   🎯 波段參考(21-45天微價內)：<i>暫無合適微價內 Call 合約</i>\n"

            blocks.append(
                f"{idx}. <b>{html.escape(stock.display_code)}</b> {html.escape(stock.name)}\n"
                f"   💰 收市價：<b>${stock.close:,.2f}</b> ｜ "
                f"📈 漲幅：<b>+{stock.pct_change:.2f}%</b> ｜ "
                f"🔥 量比：<b>{stock.vol_ratio:.2f} 倍</b>\n"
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
                f"   📊 <a href=\"{html.escape(item.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    # --- 第三部分：小資金高爆發 OTM Call 異動榜 (Top 5) ---
    blocks.append(
        "━━━━━━━━━━━━━━━━━━\n"
        f"<b>【雷達三】🔥 小資金高爆發 OTM Call 異動榜（Top {len(small_otm_items)}）</b>\n\n"
    )
    if not small_otm_items:
        blocks.append("📭 今日暫無符合小資金輕微價外 OTM Call 標準之異動合約\n\n")
    else:
        for idx, item in enumerate(small_otm_items, start=1):
            c = item.contract
            pct_str = f"{item.pct_change:+.2f}%"
            blocks.append(
                f"{idx}. <b>{html.escape(item.display_code)}</b> {html.escape(item.name)}（正股 <b>{pct_str}</b>）\n"
                f"   🎯 輕微價外 Call：<b>{html.escape(c.expiry)} {_format_strike(c.strike)}C</b>（單價 <b>${c.last_price:.2f}</b>）\n"
                f"   📦 成交張數：<b>{c.volume:,} 張</b> ｜ "
                f"🔥 Vol/OI：<b>{c.vol_oi_ratio:.2f} 倍</b> ｜ "
                f"💵 <b>{_format_usd(c.est_notional)}</b>\n"
                f"   📊 <a href=\"{html.escape(item.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    # --- 第四部分：小資金高爆發 OTM Put 異動榜 (Top 5) ---
    blocks.append(
        "━━━━━━━━━━━━━━━━━━\n"
        f"<b>【雷達四】🐻 小資金高爆發 OTM Put 異動榜（Top {len(small_otm_put_items)}）</b>\n\n"
    )
    if not small_otm_put_items:
        blocks.append("📭 今日暫無符合小資金輕微價外 OTM Put 標準之異動合約\n\n")
    else:
        for idx, item in enumerate(small_otm_put_items, start=1):
            c = item.contract
            pct_str = f"{item.pct_change:+.2f}%"
            blocks.append(
                f"{idx}. <b>{html.escape(item.display_code)}</b> {html.escape(item.name)}（正股 <b>{pct_str}</b>）\n"
                f"   🎯 輕微價外 Put：<b>{html.escape(c.expiry)} {_format_strike(c.strike)}P</b>（單價 <b>${c.last_price:.2f}</b>）\n"
                f"   📦 成交張數：<b>{c.volume:,} 張</b> ｜ "
                f"🔥 Vol/OI：<b>{c.vol_oi_ratio:.2f} 倍</b> ｜ "
                f"💵 <b>{_format_usd(c.est_notional)}</b>\n"
                f"   📊 <a href=\"{html.escape(item.tv_url, quote=True)}\">TradingView 圖表</a>\n\n"
            )

    messages: List[str] = []
    current = header
    for block in blocks:
        if len(current) + len(block) + len(footer) > 3900:
            messages.append(current.rstrip())
            current = "<b>🇺🇸 美股全維期權雷達快報（續）</b>\n━━━━━━━━━━━━━━━━━━\n"
        current += block

    current = current.rstrip() + "\n\n" + footer
    messages.append(current)
    return messages


def format_us_dual_radar_plain_report(
    candidates: List[StockCandidate],
    radar_items: List[UnusualCallRadarItem],
    small_otm_items: List[UnusualCallRadarItem],
    small_otm_put_items: List[UnusualCallRadarItem],
    scanned_count: int,
    radar_prefiltered: int,
    trade_date: str,
) -> str:
    """產生美股四雷達終端機純文字報告。"""
    lines = [
        "=" * 74,
        "美股全維期權雷達快報 | US Quad Radar (Call + Put)",
        f"交易日期：{trade_date} | 掃描有效股數：{scanned_count} 隻 | 多空活躍初篩：{radar_prefiltered} 隻",
        "=" * 74,
        f"【雷達一】五維量價共振突破名單（命中 {len(candidates)} 隻）",
        "-" * 74,
    ]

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
                lines.append(
                    f"    Call 大單：{uc.expiry} {_format_strike(uc.strike)}C | "
                    f"Vol/OI：{uc.vol_oi_ratio:.2f} 倍 | 估算成交額：{_format_usd(uc.est_notional)}"
                )
            else:
                lines.append("    Call 大單：暫無顯著期權大單異動")

            if stock.swing_call is not None:
                sc = stock.swing_call
                iv_text = f"{sc.iv_pct:.1f}%" if sc.iv_pct is not None else "N/A"
                lines.append(
                    f"    波段參考(21-45天微價內)：{sc.expiry} {_format_strike(sc.strike)}C | "
                    f"報價：${sc.last_price:,.2f} | IV：{iv_text}"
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
        lines.append("今日暫無符合機構大單標準（Vol/OI >= 1.5 倍且成交額 >= $100,000）之異動股。")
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
            f"【雷達三】小資金高爆發 OTM Call 異動榜（Top {len(small_otm_items)}）",
            "-" * 74,
        ]
    )

    if not small_otm_items:
        lines.append("今日暫無符合小資金輕微價外 OTM Call 標準（單價 <= $3.50、張數 >= 500、Vol/OI >= 2.0）之合約。")
    else:
        for idx, item in enumerate(small_otm_items, start=1):
            c = item.contract
            lines.append(
                f"{idx:>2}. {item.display_code:<8} {item.name}（正股 {item.pct_change:+.2f}%）\n"
                f"    輕微價外 Call：{c.expiry} {_format_strike(c.strike)}C | 合約單價：${c.last_price:.2f} | "
                f"成交張數：{c.volume:,} 張 | Vol/OI：{c.vol_oi_ratio:.2f} 倍 | 估算成交額：{_format_usd(c.est_notional)}\n"
                f"    TradingView：{item.tv_url}"
            )

    lines.extend(
        [
            "-" * 74,
            f"【雷達四】小資金高爆發 OTM Put 異動榜（Top {len(small_otm_put_items)}）",
            "-" * 74,
        ]
    )

    if not small_otm_put_items:
        lines.append("今日暫無符合小資金輕微價外 OTM Put 標準（現價下方 2–8%、單價 <= $3.50、張數 >= 500、Vol/OI >= 2.0）之合約。")
    else:
        for idx, item in enumerate(small_otm_put_items, start=1):
            c = item.contract
            lines.append(
                f"{idx:>2}. {item.display_code:<8} {item.name}（正股 {item.pct_change:+.2f}%）\n"
                f"    輕微價外 Put：{c.expiry} {_format_strike(c.strike)}P | 合約單價：${c.last_price:.2f} | "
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

    candidates, scanned_count, trade_date, radar_items, small_otm_items, small_otm_put_items, radar_prefiltered = run_screen(
        market=args.market,
        batch_size=args.batch_size,
        delay=args.delay,
    )

    if args.market == "HK":
        plain_report = format_plain_report(args.market, candidates, scanned_count, trade_date)
    else:
        plain_report = format_us_dual_radar_plain_report(
            candidates=candidates,
            radar_items=radar_items,
            small_otm_items=small_otm_items,
            small_otm_put_items=small_otm_put_items,
            scanned_count=scanned_count,
            radar_prefiltered=radar_prefiltered,
            trade_date=trade_date,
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

    if args.market == "HK":
        tg_messages = build_telegram_messages(args.market, candidates, scanned_count, trade_date)
    else:
        tg_messages = build_us_dual_radar_telegram_messages(
            candidates=candidates,
            radar_items=radar_items,
            small_otm_items=small_otm_items,
            small_otm_put_items=small_otm_put_items,
            scanned_count=scanned_count,
            radar_prefiltered=radar_prefiltered,
            trade_date=trade_date,
        )
    send_telegram_messages(bot_token, chat_id, tg_messages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
