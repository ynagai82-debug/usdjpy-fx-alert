import os
import json
import requests
import pandas as pd
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

# ===== 基本設定 =====

BIQUOTE_URL = "https://biquote.io/api/USDJPY/ohlc"

PARAMS = {
    "interval": "5m",
    "limit": 288
}

TRADE_SIZE = 100000
THRESHOLD = 15
TP_PIPS = 12
SL_PIPS = 8
PIP_SIZE = 0.01
SPREAD_PIPS = 0.2

STATE_FILE = Path("data/fx_monitor_state.json")
TRADE_LOG = Path("data/virtual_trades.csv")

CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN")
USER_ID = os.getenv("LINE_USER_ID")

# ===== LINE通知 =====

def send_line_message(message):

    if not CHANNEL_ACCESS_TOKEN:
        raise RuntimeError("LINE_CHANNEL_ACCESS_TOKEN is not set")

    if not USER_ID:
        raise RuntimeError("LINE_USER_ID is not set")

    url = "https://api.line.me/v2/bot/message/push"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {CHANNEL_ACCESS_TOKEN}"
    }

    payload = {
        "to": USER_ID,
        "messages": [
            {
                "type": "text",
                "text": message
            }
        ]
    }

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=15
    )

    print("LINE HTTP STATUS:", response.status_code)
    print("LINE RESPONSE BODY:", response.text)
    print("LINE RETRY AFTER:", response.headers.get("Retry-After"))

    response.raise_for_status()

# ===== 状態の読み込み・保存 =====

def load_state():

    if not STATE_FILE.exists():
        return {
            "position": None,
            "last_processed_time": None
        }

    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state):

    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def send_pending_notification(state):

    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    current_month = now.strftime("%Y-%m")

    queue = state.get("pending_notifications") or []

    # 旧形式の通知を新形式に変換
    old_message = state.get("pending_notification")

    if old_message:
        if "BUY SIGNAL" in old_message:
            queue.append({
                "type": "buy",
                "message": old_message
            })
        else:
            queue.append({
                "type": "exit",
                "message": old_message
            })

        state["pending_notification"] = None

    # キュー内の古い文字列形式も変換
    converted_queue = []

    for item in queue:
        if isinstance(item, str):
            if "BUY SIGNAL" in item:
                converted_queue.append({
                    "type": "buy",
                    "message": item
                })
            else:
                converted_queue.append({
                    "type": "exit",
                    "message": item
                })
        elif isinstance(item, dict):
            converted_queue.append(item)

    queue = converted_queue

    # 月が変わったらBUY通知だけ破棄
    if state.get("line_month") != current_month:

        queue = [
            item for item in queue
            if item.get("type") == "exit"
        ]

        state["line_month"] = current_month
        state["line_monthly_count"] = 0

    count = state.get("line_monthly_count", 0)

    state["pending_notifications"] = queue

    # 日本時間08:00〜21:59のみ送信
    if not (8 <= now.hour < 22):
        save_state(state)
        print("通知時間外のためLINE送信を保留します")
        return

    # 月200通まで、1回の監視につき最大1通
    if queue and count < 200:

        notification = queue[0]
        message = notification["message"]

        try:
            send_line_message(message)

        except requests.exceptions.HTTPError as e:

            if e.response is not None and e.response.status_code == 429:
                print("LINE月間上限到達。通知送信を停止します")

                state["line_monthly_count"] = 200
                state["pending_notifications"] = queue

                save_state(state)
                return

            raise

        # 送信成功後にキューから削除
        queue.pop(0)
        count += 1
        
        state["pending_notifications"] = queue
        state["line_monthly_count"] = count

        save_state(state)

        print("LINE送信成功:", count, "/ 200")

    if count >= 200:
        print("月間LINE送信上限200通に到達しました")

    save_state(state)

# ===== 仮想取引の記録 =====

def record_trade(position, exit_time, exit_price, reason):

    profit = TRADE_SIZE * (
        exit_price - position["entry_price"]
    )

    result = {
        "EntryTime": position["entry_time"],
        "ExitTime": exit_time,
        "EntryPrice": position["entry_price"],
        "ExitPrice": exit_price,
        "Quantity": TRADE_SIZE,
        "Result": reason,
        "ProfitYen": round(profit, 0)
    }

    TRADE_LOG.parent.mkdir(parents=True, exist_ok=True)

    if TRADE_LOG.exists():
        existing = pd.read_csv(TRADE_LOG)

        duplicate = (
            (existing["EntryTime"] == result["EntryTime"])
            & (existing["ExitTime"] == result["ExitTime"])
        ).any()

        if duplicate:
            print("決済記録は登録済みです")
            return profit

    log_df = pd.DataFrame([result])

    log_df.to_csv(
        TRADE_LOG,
        mode="a" if TRADE_LOG.exists() else "w",
        header=not TRADE_LOG.exists(),
        index=False,
        encoding="utf-8-sig"
    )

    return profit


# ===== 仮想決済判定 =====

def check_virtual_exit(position, bar):

    # BiQuoteのMid価格からBid価格を計算
    half_spread = SPREAD_PIPS * PIP_SIZE / 2

    bid_high = float(bar["High"]) - half_spread
    bid_low = float(bar["Low"]) - half_spread

    tp = position["tp_price"]
    sl = position["sl_price"]

    # 同じ足でTPとSLの両方に到達した場合はSL優先
    if bid_low <= sl and bid_high >= tp:
        return "SL", sl

    if bid_low <= sl:
        return "SL", sl

    if bid_high >= tp:
        return "TP", tp

    return None, None

# ===== メイン処理 =====

japan_holidays = {
    "2025-01-01", "2025-01-13", "2025-02-11",
    "2025-02-23", "2025-02-24", "2025-03-20",
    "2025-04-29", "2025-05-03", "2025-05-04",
    "2025-05-05", "2025-05-06", "2025-07-21",
    "2025-08-11", "2025-09-15", "2025-09-23",
    "2025-10-13", "2025-11-03", "2025-11-23",
    "2025-11-24",
    "2026-01-01", "2026-01-12", "2026-02-11",
    "2026-02-23", "2026-03-20", "2026-04-29",
    "2026-05-03", "2026-05-04", "2026-05-05",
    "2026-05-06", "2026-07-20", "2026-08-11",
    "2026-09-21", "2026-09-22", "2026-09-23",
    "2026-10-12", "2026-11-03", "2026-11-23",
    "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-21", "2027-03-22", "2027-04-29", "2027-05-03", "2027-05-04", "2027-05-05", "2027-07-19", "2027-08-11", "2027-09-20", "2027-09-23", "2027-10-11", "2027-11-03", "2027-11-23",
}

# ===== 米国市場の終日休場日 =====
us_holidays = {
    "2025-01-01", "2025-01-09", "2025-01-20",
    "2025-02-17", "2025-04-18", "2025-05-26",
    "2025-06-19", "2025-07-04", "2025-09-01",
    "2025-11-27", "2025-12-25",
    "2026-01-01", "2026-01-19", "2026-02-16",
    "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26",
    "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}

def main():

    print("===== USDJPY FX MONITOR =====")

    # 最新データ取得
    response = requests.get(
        BIQUOTE_URL,
        params=PARAMS,
        timeout=30
    )

    print("BIQUOTE HTTP STATUS:", response.status_code)
    response.raise_for_status()

    bars = response.json()["bars"]

    confirmed_bars = [
        bar for bar in bars
        if not bar["isOpen"]
    ]

    if len(confirmed_bars) < 16:
        raise RuntimeError("確定足データが不足しています")

    df = pd.DataFrame(confirmed_bars)

    df["Time"] = (
        pd.to_datetime(df["openTime"], utc=True)
        .dt.tz_convert("Asia/Tokyo")
        .dt.tz_localize(None)
    )

    df = df.rename(columns={
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close"
    })

    df = (
        df.sort_values("Time")
        .drop_duplicates(subset=["Time"], keep="last")
        .reset_index(drop=True)
    )

    # データ鮮度確認
    latest = df.iloc[-1]

    now = datetime.now(
        ZoneInfo("Asia/Tokyo")
    ).replace(tzinfo=None)

    age_minutes = (
        now - latest["Time"]
    ).total_seconds() / 60

    print("現在時刻:", now)
    print("最新確定足:", latest["Time"])
    print("データ経過分:", round(age_minutes, 1))


    # Stochastic 14,3,3
    lowest_low = df["Low"].rolling(14).min()
    highest_high = df["High"].rolling(14).max()

    range14 = highest_high - lowest_low

    raw_k = (
        (df["Close"] - lowest_low)
        / range14
        * 100
    ).where(range14 != 0)

    df["K"] = raw_k.rolling(3, min_periods=3).mean()
    df["D"] = df["K"].rolling(3, min_periods=3).mean()

    latest = df.iloc[-1]

    if pd.isna(latest["K"]) or pd.isna(latest["D"]):
        raise RuntimeError("Stochasticを計算できません")

    print("Close:", latest["Close"])
    print("K:", round(latest["K"], 2))
    print("D:", round(latest["D"], 2))

    state = load_state()

    send_pending_notification(state)

    position = state.get("position")
    last_processed = state.get("last_processed_time")

    
    # ===== 保有中なら仮想決済を確認 =====

    if position is not None:

        print("仮想ポジション保有中")
        print("Entry:", position["entry_price"])
        print("TP:", position["tp_price"])
        print("SL:", position["sl_price"])

        if last_processed:
            new_bars = df[
                df["Time"] > pd.Timestamp(last_processed)
            ]
        else:
            new_bars = df[
                df["Time"] > pd.Timestamp(position["entry_time"])
            ]

        closed = False

        for _, bar in new_bars.iterrows():

            reason, exit_price = check_virtual_exit(
                position,
                bar
            )

            if reason is None:
                continue

            exit_time = bar["Time"].strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            profit = record_trade(
                position,
                exit_time,
                float(exit_price),
                reason
            )

            if reason == "TP":
                result_text = "利確"
            else:
                result_text = "損切"

            message = (
                f"【USDJPY 仮想決済：{result_text}】\n"
                f"決済時刻: {exit_time}\n"
                f"Entry: {position['entry_price']:.3f}\n"
                f"Exit: {exit_price:.3f}\n"
                f"数量: {TRADE_SIZE:,}通貨\n"
                f"損益: {profit:+,.0f}円"
            )

            state["position"] = None
            state["last_processed_time"] = (
                latest["Time"].strftime("%Y-%m-%d %H:%M:%S")
            )
            state.setdefault("pending_notifications", []).append({
                "type": "exit",
                "message": message
            })
            state["pending_notification"] = None

            save_state(state)

            print("仮想決済:", reason)
            print("損益:", f"{profit:+,.0f}円")

            closed = True
            break

        if not closed:
            state["last_processed_time"] = (
                latest["Time"].strftime("%Y-%m-%d %H:%M:%S")
            )
            save_state(state)
            print("仮想ポジション継続中")

        return

    # ===== 新規BUY判定 =====

    signal_time = latest["Time"].strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    if last_processed == signal_time:
        print("この足は判定済みです")
        return

    bar_time = latest['Time']
    date_text = bar_time.strftime('%Y-%m-%d')
    weekday = bar_time.weekday()
    hour = bar_time.hour
    minute = bar_time.minute

    holiday = date_text in japan_holidays or date_text in us_holidays
    trade_time = (
        (weekday == 0 and hour >= 7)
        or weekday in (1, 2, 3, 4)
        or (weekday == 5 and hour < 5)
    )

    if holiday or not trade_time:
        print('休場日または取引時間外：新規BUYを見送ります')
        state['last_processed_time'] = signal_time
        save_state(state)
        return

    if age_minutes < 0 or age_minutes > 15:
        raise RuntimeError("データが古いため新規BUY判定を中止します")

    buy_signal = (
        latest["K"] > latest["D"]
        and latest["K"] < THRESHOLD
    )

    state["last_processed_time"] = signal_time

    if not buy_signal:
        print("BUY SIGNAL: NONE")
        save_state(state)
        return

    # ===== 仮想ポジション開始 =====

    entry_price = float(latest["Close"]) + (SPREAD_PIPS * PIP_SIZE / 2)

    position = {
        "entry_time": signal_time,
        "entry_price": entry_price,
        "tp_price": entry_price + TP_PIPS * PIP_SIZE,
        "sl_price": entry_price - SL_PIPS * PIP_SIZE
    }

    message = (
        "【USDJPY BUY SIGNAL】\n"
        f"判定時刻: {signal_time}\n"
        f"Entry: {entry_price:.3f}\n"
        f"TP: {position['tp_price']:.3f} (+{TP_PIPS} pips)\n"
        f"SL: {position['sl_price']:.3f} (-{SL_PIPS} pips)\n"
        f"数量: {TRADE_SIZE:,}通貨\n"
        f"K: {latest['K']:.2f}\n"
        f"D: {latest['D']:.2f}\n"
        "仮想ポジションを開始しました"
    )

    state["position"] = position
    state["last_processed_time"] = signal_time
    state.setdefault("pending_notifications", []).append({
        "type": "buy",
        "message": message
    })

    state["pending_notification"] = None

    save_state(state)

    print("BUY通知送信・仮想ポジション開始")


if __name__ == "__main__":
    main()
