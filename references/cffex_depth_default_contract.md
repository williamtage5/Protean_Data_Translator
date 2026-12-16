# User-approved CFFEX default conversion contract

Approved in the interactive three-step review on 2026-12-16.
Pair: ddb.cffex.depth@1 -> rates.cffex.depth@1, rule=default, update=False.
Candidate name: ddb_cffex_depth_2_rates_cffex_depth.

One immutable, deterministic, stateless input mapping produces exactly one
41-field output mapping. No I/O or callbacks in convert. Standard library only.
Use datetime as naive Beijing wall time, never timestamp; render source_time
and recv_time identically as YYYY-MM-DD HH:MM:SS.ffffff. Both dates are its date.
Require a nonblank symbol; preserve it as instrument_id. Require source=CFFEX.
Datetime must contain date and seconds, T or space separator, no timezone,
at most six fractional digits, and a valid calendar/time.

Mappings: prevPrice->pre_close_price, preSettlementPrice->pre_settlement_price,
lastPrice->last_price, openPrice->open_price, openInterest->open_interest,
volume->volume (incremental lots), turnover->turnover (cumulative yuan).
closePrice->close_price and settlementPrice->settlement_price: zero becomes
null, otherwise preserve. Preserve price precision. Amount is int(round(value))
with Python ties-to-even semantics, not decimal half-up.

Both sides: zip Price/Qty lists by index; equal lengths 0..5 required.
Validate all prices as finite nonnegative numbers, all sizes as nonnegative
integers excluding bool, even when a paired zero would remove that level.
Drop levels having zero price or size; retain order. Encode compact JSON strings.
Each level contains size, price, dataSource=CFFEX and these 23 null fields:
quotePrcType, provider, providerName, quoteId, quoteTime, settleType,
realTimeTakeOver, yield, clearMethod, deliveryType, sourceTime, orgPriceLevel,
priceType, mdEntrySizeString, mdEntryPx, yieldType, text, settleTypeStr,
t1_0Size, t0WholeSize, t1WholeSize, t1_0WholeSize, bargainFlag.
Empty side is the string []; empty both sides still emits a row.

Constants: id=0; highest_price, lowest_price, upper_limit_price,
lower_limit_price=0.0; pre_open_interest, his_highest_price, his_lowest_price,
latest_volume, init_volume, change_volume, bid_imply_volume, ask_imply_volume,
total_bid_volume, total_ask_volume=0; settlement_group_id, instrument_id1,
instrument_id2, instrument_name=""; settlement_id, pre_delta, curr_delta,
avg_price=null; arbi_type is a single NUL character.

Required input fields: symbol, datetime, source, lastPrice, preSettlementPrice,
prevPrice, openPrice, closePrice, settlementPrice, bidPrice, bidQty, askPrice,
askQty, volume, turnover, openInterest. Missing/null errors. No numeric strings
or bools as numbers. Scalar prices and amount must be nonnegative and finite;
volume/openInterest must be nonnegative integers. All invalid input raises.
Ignore timestamp, lastYTM, bidYTM, askYTM, bidProvider, askProvider and extras,
including when missing/null. No accumulated totals or inferred historical data.

Evidence: five registered source records with independently authored expected
outputs derived from this approved contract. These are rule-derived pairs,
NOT temporally matched upstream/downstream observations. Do not select any
registered source/target row indices as pairs. Registered target samples are
structural references only. Both schema record_count values say ten although
actual files contain five each. Keep original registered evidence unchanged.
Target close_price and settlement_price were observed only as null; business
contract permits nonnegative price or null. Verify nonzero cases explicitly.
Zero defaults are unknown-value sentinels, recv_time is a fallback and id=0
is not a unique database key. Leave publication pending user approval.
