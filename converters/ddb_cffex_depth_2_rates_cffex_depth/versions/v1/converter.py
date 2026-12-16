"""CFFEX snapshot conversion under the user-approved default contract."""

import json
import math
import re
from collections.abc import Mapping
from datetime import datetime


ENTRY_NULL_FIELDS = (
    "quotePrcType", "provider", "providerName", "quoteId", "quoteTime",
    "settleType", "realTimeTakeOver", "yield", "clearMethod", "deliveryType",
    "sourceTime", "orgPriceLevel", "priceType", "mdEntrySizeString",
    "mdEntryPx", "yieldType", "text", "settleTypeStr", "t1_0Size",
    "t0WholeSize", "t1WholeSize", "t1_0WholeSize", "bargainFlag",
)


def _number(value, field, integer):
    if type(value) not in (int, float) or (integer and type(value) is not int):
        raise ValueError(field + " must be a number" + (" of integer type" if integer else ""))
    if (type(value) is float and not math.isfinite(value)) or value < 0:
        raise ValueError(field + " must be non-negative and finite")
    return value


def _entries(record, side):
    prices = record[side + "Price"]
    quantities = record[side + "Qty"]
    if not isinstance(prices, list) or not isinstance(quantities, list):
        raise ValueError(side + " prices and quantities must be lists")
    if len(prices) != len(quantities) or len(prices) > 5:
        raise ValueError(side + " arrays must have equal lengths between zero and five")
    entries = []
    for index, (price, size) in enumerate(zip(prices, quantities)):
        price = _number(price, side + "Price[" + str(index) + "]", False)
        size = _number(size, side + "Qty[" + str(index) + "]", True)
        if price == 0 or size == 0:
            continue
        entry = {"size": size, "price": price}
        entry.update({field: None for field in ENTRY_NULL_FIELDS})
        entry["dataSource"] = "CFFEX"
        entries.append(entry)
    return json.dumps(entries, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def convert(record):
    if not isinstance(record, Mapping):
        raise ValueError("record must be a mapping")
    required = (
        "symbol", "datetime", "source", "lastPrice", "preSettlementPrice",
        "prevPrice", "openPrice", "closePrice", "settlementPrice",
        "bidPrice", "bidQty", "askPrice", "askQty", "volume", "turnover",
        "openInterest",
    )
    for field in required:
        if field not in record or record[field] is None:
            raise ValueError(field + " is required and cannot be null")
    if not isinstance(record["symbol"], str) or not record["symbol"].strip():
        raise ValueError("symbol must be a non-empty string")
    if not isinstance(record["source"], str) or record["source"] != "CFFEX":
        raise ValueError("source must be CFFEX")
    value = record["datetime"]
    if not isinstance(value, str) or re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?",
        value,
    ) is None:
        raise ValueError("datetime must be a timezone-free ISO datetime with at most six fractional digits")
    instant = datetime.fromisoformat(value)
    source_time = instant.isoformat(sep=" ", timespec="microseconds")
    day = instant.date().isoformat()
    prices = {}
    for field in (
        "lastPrice", "preSettlementPrice", "prevPrice", "openPrice",
        "closePrice", "settlementPrice",
    ):
        prices[field] = _number(record[field], field, False)
    volume = _number(record["volume"], "volume", True)
    interest = _number(record["openInterest"], "openInterest", True)
    turnover = _number(record["turnover"], "turnover", False)
    bids = _entries(record, "bid")
    asks = _entries(record, "ask")
    return {
        "id": 0,
        "trading_day": day,
        "settlement_group_id": "",
        "settlement_id": None,
        "pre_settlement_price": prices["preSettlementPrice"],
        "pre_close_price": prices["prevPrice"],
        "pre_open_interest": 0,
        "pre_delta": None,
        "open_price": prices["openPrice"],
        "highest_price": 0.0,
        "lowest_price": 0.0,
        "close_price": None if prices["closePrice"] == 0 else prices["closePrice"],
        "upper_limit_price": 0.0,
        "lower_limit_price": 0.0,
        "settlement_price": None if prices["settlementPrice"] == 0 else prices["settlementPrice"],
        "curr_delta": None,
        "last_price": prices["lastPrice"],
        "volume": volume,
        "turnover": int(round(turnover)),
        "open_interest": interest,
        "instrument_id": record["symbol"],
        "action_day": day,
        "his_highest_price": 0,
        "his_lowest_price": 0,
        "latest_volume": 0,
        "init_volume": 0,
        "change_volume": 0,
        "bid_imply_volume": 0,
        "ask_imply_volume": 0,
        "avg_price": None,
        "arbi_type": "\u0000",
        "instrument_id1": "",
        "instrument_id2": "",
        "instrument_name": "",
        "total_bid_volume": 0,
        "total_ask_volume": 0,
        "ask_entry_list": asks,
        "bid_entry_list": bids,
        "source_time": source_time,
        "source_from": "CFFEX",
        "recv_time": source_time,
    }
