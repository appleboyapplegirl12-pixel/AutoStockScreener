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
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import html
import logging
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
class StockCandidate:
    ticker: str
    display_code: str
    name: str
    close: float
    pct_change: float
    vol_ratio: float
    tv_url: str
    trade_date: str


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


def run_screen(
    market: str,
    batch_size: int = 50,
    delay: float = 1.2,
) -> Tuple[List[StockCandidate], int, str]:
    """執行指定市場的完整五維選股掃描。"""
    universe = get_hk_universe() if market == "HK" else get_us_universe()
    tickers = list(universe.keys())

    data_map = download_market_data(tickers, batch_size=batch_size, delay=delay)
    latest_date = _determine_latest_market_date(data_map)
    latest_date_str = latest_date.strftime("%Y-%m-%d") if latest_date is not None else datetime.now(HKT).strftime("%Y-%m-%d")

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
            )
        )

    # 按量比倍數由高至低排序，優先展示機構放量最顯著的突破股
    matches.sort(key=lambda item: item.vol_ratio, reverse=True)
    logger.info("篩選完成：共掃描 %d 隻有效股票，命中 %d 隻符合五維共振。", len(data_map), len(matches))
    return matches, len(data_map), latest_date_str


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
        block = (
            f"{idx}. <b>{html.escape(code_str)}</b> {html.escape(stock.name)}\n"
            f"   💰 收市價：<b>{currency}{stock.close:,.2f}</b> ｜ "
            f"📈 漲幅：<b>+{stock.pct_change:.2f}%</b>\n"
            f"   🔥 量比：<b>{stock.vol_ratio:.2f} 倍</b> ｜ "
            f"<a href=\"{html.escape(stock.tv_url, quote=True)}\">📊 TradingView 圖表</a>\n\n"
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
            lines.append(
                f"{idx:>2}. {code_str:<10} {stock.name}\n"
                f"    收市價：{currency}{stock.close:,.2f} | "
                f"漲幅：+{stock.pct_change:.2f}% | "
                f"量比：{stock.vol_ratio:.2f} 倍\n"
                f"    TradingView：{stock.tv_url}"
            )
    lines.append("=" * 68)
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
    logger.info("啟動五維量價共振選股機械人（目標市場：%s）", args.market)

    candidates, scanned_count, trade_date = run_screen(
        market=args.market,
        batch_size=args.batch_size,
        delay=args.delay,
    )

    plain_report = format_plain_report(args.market, candidates, scanned_count, trade_date)
    print("\n" + plain_report + "\n")

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if args.dry_run or not bot_token or not chat_id:
        if not args.dry_run:
            logger.info("未偵測到 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 環境變數，已於終端機直接輸出結果。")
        else:
            logger.info("Dry-run 模式：略過 Telegram 推送。")
        return 0

    tg_messages = build_telegram_messages(args.market, candidates, scanned_count, trade_date)
    send_telegram_messages(bot_token, chat_id, tg_messages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
