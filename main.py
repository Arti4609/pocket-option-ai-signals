from __future__ import annotations

import csv
import threading
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import pandas as pd

from market_data import fetch_market_data, SUPPORTED_ASSETS
from strategy import analyze_market, backtest_signals
from updater import check_for_update, download_and_install_update, UpdateError
from signal_tracker import record_signal, resolve_signals, get_stats, OUTCOMES_FILE

APP_DIR = Path(__file__).resolve().parent
LOG_PATH = APP_DIR / "signals_log_v2.csv"
POLL_SECONDS = 5
ENTRY_WINDOW_SECONDS = 10


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def append_signal(row: dict) -> None:
    fields = [
        "signal_time_utc", "asset", "direction", "score", "strength",
        "quality", "entry_window_seconds", "reference_price", "candle_time_utc",
        "trend_1m", "trend_5m", "trend_15m", "pattern", "momentum",
        "rsi", "data_source", "strategy_version"
    ]
    new_file = not LOG_PATH.exists()
    with LOG_PATH.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in fields})


class SignalsApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Pocket Option AI Signals V2.3.1")
        self.root.geometry("1380x790")
        self.root.minsize(1100, 650)
        self.running = False
        self.worker_busy = False
        self.after_id = None
        self.last_signal_candle: dict[str, str] = {}
        self.latest_results: dict[str, dict] = {}
        self.timer_minute_key = None
        self.timer_notified: set[int] = set()
        self._timer_after_id = None
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._refresh_stats_label()
        self._tick_clock()

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        main = ttk.Frame(self.root, padding=13)
        main.pack(fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x")
        ttk.Label(top, text="POCKET OPTION AI SIGNALS", font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(top, text="V2.3.1  •  Forex + Crypto  •  MTF 1m/5m/15m",
                  font=("Segoe UI", 10)).pack(side="right")

        warning = (
            "Сканер не підключається до Pocket Option і не відкриває угоди. "
            "Сигнали аналітичні; таймер показує коротке вікно після закриття свічки, а не гарантує вдалий вхід."
        )
        ttk.Label(main, text=warning, foreground="#8a4b08", wraplength=1300).pack(anchor="w", pady=(7, 10))

        controls = ttk.Frame(main)
        controls.pack(fill="x", pady=(0, 9))
        self.start_btn = ttk.Button(controls, text="▶ Почати сканування", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(controls, text="■ Зупинити", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.scan_btn = ttk.Button(controls, text="Оновити зараз", command=self.scan_once)
        self.scan_btn.pack(side="left")
        self.backtest_btn = ttk.Button(controls, text="Тест CSV-історії", command=self.run_backtest)
        self.backtest_btn.pack(side="left", padx=6)
        self.stats_btn = ttk.Button(controls, text="Статистика", command=self.show_stats)
        self.stats_btn.pack(side="left", padx=6)
        self.update_btn = ttk.Button(controls, text="Перевірити оновлення", command=self.check_updates)
        self.update_btn.pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="Очікує запуску")
        ttk.Label(controls, textvariable=self.status_var).pack(side="right")
        timer_row = ttk.Frame(main)
        timer_row.pack(fill="x", pady=(0, 8))
        self.candle_timer_var = tk.StringVar(value="До закриття 1m свічки: --")
        ttk.Label(timer_row, textvariable=self.candle_timer_var,
                  font=("Segoe UI", 10, "bold")).pack(side="left")
        self.stats_var = tk.StringVar(value="Паперова статистика: очікування результатів")
        ttk.Label(timer_row, textvariable=self.stats_var,
                  foreground="#555").pack(side="right")

        columns = ("asset", "signal", "strength", "quality", "trend", "pattern",
                   "momentum", "timer", "price", "source")
        headings = {
            "asset": "Актив", "signal": "Сигнал", "strength": "Сила",
            "quality": "Якість", "trend": "Тренд 1m/5m/15m",
            "pattern": "Модель", "momentum": "Імпульс",
            "timer": "Вікно входу", "price": "Ціна", "source": "Джерело"
        }
        widths = {"asset": 95, "signal": 90, "strength": 70, "quality": 85,
                  "trend": 135, "pattern": 105, "momentum": 95,
                  "timer": 110, "price": 115, "source": 190}
        self.table = ttk.Treeview(main, columns=columns, show="headings", height=10)
        for col in columns:
            self.table.heading(col, text=headings[col])
            self.table.column(col, width=widths[col], anchor="center")
        self.table.pack(fill="x")
        self.table.tag_configure("CALL", foreground="#087a35")
        self.table.tag_configure("PUT", foreground="#b42318")
        self.table.tag_configure("WAIT", foreground="#555555")
        self.table.tag_configure("ERROR", foreground="#b42318")

        lower = ttk.Frame(main)
        lower.pack(fill="both", expand=True, pady=(12, 0))
        left = ttk.Frame(lower)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.Frame(lower, width=390)
        right.pack(side="right", fill="both", padx=(12, 0))
        ttk.Label(left, text="Журнал подій", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.log = tk.Text(left, height=12, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, pady=(5, 0))
        ttk.Label(right, text="Пояснення сигналу", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.details = tk.Text(right, width=48, height=17, wrap="word", state="disabled",
                               font=("Segoe UI", 9))
        self.details.pack(fill="both", expand=True, pady=(5, 0))
        self.table.bind("<<TreeviewSelect>>", self.show_selected_details)

        footer = (
            "Джерела: Binance Spot для криптовалют; Yahoo Finance для Forex (можлива затримка). "
            "5m/15m формуються агрегуванням отриманих 1m свічок. Порівнюйте ціну/час із Pocket Option. "
            "Не використовувати як підтверджений торговий сигнал без демо-тесту. "
            "Паперова статистика — лише напрямок наступної 1m свічки."
        )
        ttk.Label(main, text=footer, foreground="#555", wraplength=1300).pack(anchor="w", pady=(8, 0))

    def log_message(self, message: str):
        stamp = utc_now().strftime("%H:%M:%S UTC")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] {message}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def set_details(self, text: str):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("end", text)
        self.details.configure(state="disabled")

    def start(self):
        if self.running:
            return
        self.running = True
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("Сканування працює")
        self.log_message(f"Сканування запущено. Перевірка кожні {POLL_SECONDS} секунд.")
        self.scan_once()

    def stop(self):
        self.running = False
        if self.after_id:
            self.root.after_cancel(self.after_id)
            self.after_id = None
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.status_var.set("Зупинено")
        self.log_message("Сканування зупинено.")

    def scan_once(self):
        if self.worker_busy:
            return
        self.worker_busy = True
        self.scan_btn.configure(state="disabled")
        self.status_var.set("Оновлення котирувань…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        results = []
        for asset, meta in SUPPORTED_ASSETS.items():
            try:
                df, source = fetch_market_data(asset, meta)
                result = analyze_market(df, asset, source, ENTRY_WINDOW_SECONDS)
                results.append((asset, result, df, None))
            except Exception as exc:
                results.append((asset, None, None, str(exc)))
        self.root.after(0, lambda: self._render_results(results))

    def _render_results(self, results):
        self.worker_busy = False
        self.scan_btn.configure(state="normal")
        self.table.delete(*self.table.get_children())
        good = 0
        for asset, r, candles, error in results:
            if error:
                self.table.insert("", "end", values=(asset, "ПОМИЛКА", "—", "—", "—",
                    "—", "—", "—", "—", error), tags=("ERROR",))
                self.log_message(f"{asset}: помилка котирувань: {error}")
                continue

            good += 1
            self.latest_results[asset] = r
            if resolve_signals(APP_DIR, asset, candles):
                self._refresh_stats_label()
            trend = f'{r["trend_1m"]}/{r["trend_5m"]}/{r["trend_15m"]}'
            timer = f'{r["entry_seconds_left"]} с' if r["entry_seconds_left"] > 0 else "ЗАКРИТО"
            self.table.insert("", "end", values=(
                asset, r["direction"], f'{r["strength"]}/100', r["quality"],
                trend, r["pattern"], r["momentum"], timer,
                f'{r["close"]:.7g}', r["source"]
            ), tags=(r["direction"],))

            candle_key = r["candle_time"].isoformat()
            if r["direction"] in ("CALL", "PUT") and self.last_signal_candle.get(asset) != candle_key:
                self.last_signal_candle[asset] = candle_key
                row = {
                    "signal_time_utc": utc_now().isoformat(),
                    "asset": asset,
                    "direction": r["direction"],
                    "score": r["score"],
                    "strength": r["strength"],
                    "quality": r["quality"],
                    "entry_window_seconds": r["entry_seconds_left"],
                    "reference_price": r["close"],
                    "candle_time_utc": candle_key,
                    "trend_1m": r["trend_1m"],
                    "trend_5m": r["trend_5m"],
                    "trend_15m": r["trend_15m"],
                    "pattern": r["pattern"],
                    "momentum": r["momentum"],
                    "rsi": round(r["rsi"], 2),
                    "data_source": r["source"],
                    "strategy_version": "2.3.1"
                }
                append_signal(row)
                record_signal(APP_DIR, {
                    "signal_time_utc": row["signal_time_utc"],
                    "asset": asset,
                    "direction": r["direction"],
                    "reference_price": float(r["close"]),
                    "candle_time_utc": candle_key,
                })
                self.log_message(
                    f'{asset}: {r["direction"]}, сила {r["strength"]}/100, '
                    f'якість {r["quality"]}, модель {r["pattern"]}.'
                )

        self.status_var.set(f"Оновлено {utc_now().strftime('%H:%M:%S UTC')} • активів: {good}/6")
        if self.running:
            self.after_id = self.root.after(POLL_SECONDS * 1000, self.scan_once)

    def show_selected_details(self, _event=None):
        selected = self.table.selection()
        if not selected:
            return
        values = self.table.item(selected[0], "values")
        asset = values[0]
        r = self.latest_results.get(asset)
        if not r:
            self.set_details(f"{asset}\n\nДані недоступні.")
            return
        reasons = "\n".join(f"• {reason}" for reason in r["reasons"])
        detail = (
            f"АКТИВ: {asset}\nСИГНАЛ: {r['direction']}\n"
            f"СИЛА: {r['strength']}/100 (внутрішня оцінка правил, не ймовірність)\n"
            f"ЯКІСТЬ: {r['quality']}\nМОДЕЛЬ: {r['pattern']}\nІМПУЛЬС: {r['momentum']}\n\n"
            f"Тренд 1m: {r['trend_1m']}\nТренд 5m: {r['trend_5m']}\nТренд 15m: {r['trend_15m']}\n"
            f"RSI: {r['rsi']:.1f}\nЦіна: {r['close']:.8g}\n"
            f"Час свічки UTC: {r['candle_time']}\nДжерело: {r['source']}\n\n"
            f"ПОЯСНЕННЯ:\n{reasons}\n\n"
            f"ТАЙМЕР: {r['entry_seconds_left']} секунд до завершення умовного вікна.\n"
            "Вікно відраховується від закриття останньої 1m свічки. Якщо воно минуло — "
            "новий вхід за цим сигналом не пропонується.\n\n"
            "Це дослідницький сканер. Сила/якість не є підтвердженою ймовірністю виграшу.\n"
            "Паперова статистика оцінює лише напрямок наступної завершеної 1m свічки, "
            "а не фактичний результат угоди Pocket Option."
        )
        self.set_details(detail)

    def _refresh_stats_label(self):
        stats = get_stats(APP_DIR)
        total = stats["wins"] + stats["losses"]
        if total:
            self.stats_var.set(
                f"Паперова оцінка наступної 1m свічки: {stats['wins']}+/ "
                f"{stats['losses']}- • {stats['accuracy']:.1f}% • нічиї: {stats['draws']}"
            )
        else:
            self.stats_var.set("Паперова статистика: ще немає завершених оцінок")

    def show_stats(self):
        stats = get_stats(APP_DIR)
        lines = [
            "ПАПЕРОВА ОЦІНКА НАСТУПНОЇ 1m СВІЧКИ",
            "",
            f"WIN: {stats['wins']}",
            f"LOSS: {stats['losses']}",
            f"DRAW: {stats['draws']}",
            f"Точність напрямку без нічиїх: {stats['accuracy']:.1f}%",
            "",
            "ПО АКТИВАХ:",
        ]
        if stats["by_asset"]:
            for asset, item in sorted(stats["by_asset"].items()):
                decided = item["wins"] + item["losses"]
                accuracy = 100 * item["wins"] / decided if decided else 0.0
                lines.append(
                    f"{asset}: {item['wins']} WIN / {item['losses']} LOSS / "
                    f"{item['draws']} DRAW — {accuracy:.1f}%"
                )
        else:
            lines.append("Поки немає завершених оцінок.")
        lines.extend([
            "",
            "Це лише напрямок наступної завершеної 1m свічки відносно ціни сигналу.",
            "Це НЕ фактичний результат угоди Pocket Option і НЕ прибутковість."
        ])
        messagebox.showinfo("Статистика сигналів", "\n".join(lines))

    def _tick_clock(self):
        now = utc_now()
        seconds = 60 - (now.second + now.microsecond / 1_000_000)
        remaining = max(0, int(seconds + 0.999))
        self.candle_timer_var.set(
            f"До закриття поточної хвилини (UTC): {remaining:02d} с"
        )
        minute_key = now.strftime("%Y-%m-%d %H:%M")
        if minute_key != self.timer_minute_key:
            self.timer_minute_key = minute_key
            self.timer_notified.clear()
        for threshold in (10, 5, 3):
            if remaining <= threshold and threshold not in self.timer_notified:
                self.timer_notified.add(threshold)
                self.log_message(
                    f"Таймер: до межі наступної 1m свічки приблизно {threshold} с. "
                    "Дочекайтеся закриття та оновлення котирувань."
                )
        self._timer_after_id = self.root.after(250, self._tick_clock)

    def check_updates(self):
        self.update_btn.configure(state="disabled")
        self.status_var.set("Перевірка оновлень…")
        self.log_message("Перевіряю наявність оновлень.")
        threading.Thread(target=self._check_updates_worker, daemon=True).start()

    def _check_updates_worker(self):
        try:
            info = check_for_update(APP_DIR)
            self.root.after(0, lambda: self._show_update_result(info))
        except Exception as exc:
            self.root.after(0, lambda: self._update_error(str(exc)))

    def _show_update_result(self, info):
        self.update_btn.configure(state="normal")
        self.status_var.set("Готово")
        if not info.get("configured"):
            messagebox.showinfo(
                "Оновлення",
                "Механізм оновлення встановлено, але джерело оновлень ще не налаштоване.\\n\\n"
                "Щоб кнопка могла знаходити нові версії, програму потрібно один раз під'єднати "
                "до репозиторію релізів. До цього моменту оновлення встановлюються окремим ZIP-архівом."
            )
            self.log_message("Джерело оновлень не налаштоване.")
            return
        if not info.get("available"):
            messagebox.showinfo("Оновлення", f"Установлена версія: {info['current']}\\nНова версія не знайдена.")
            self.log_message("Встановлена остання доступна версія.")
            return
        answer = messagebox.askyesno(
            "Доступне оновлення",
            f"Поточна версія: {info['current']}\\nНова версія: {info['latest']}\\n\\n"
            "Завантажити та встановити? Програма автоматично перезапуститься."
        )
        if answer:
            self.update_btn.configure(state="disabled")
            self.status_var.set("Завантаження оновлення…")
            threading.Thread(target=self._install_update_worker, args=(info,), daemon=True).start()

    def _install_update_worker(self, info):
        try:
            update_zip = download_and_install_update(APP_DIR, info)
            self.root.after(0, lambda: self._launch_update_helper(update_zip))
        except Exception as exc:
            self.root.after(0, lambda: self._update_error(str(exc)))

    def _launch_update_helper(self, update_zip):
        import subprocess
        import sys
        helper = APP_DIR / "updater_apply.py"
        subprocess.Popen([
            sys.executable, str(helper), str(update_zip), str(APP_DIR), str(os.getpid())
        ], cwd=str(APP_DIR), close_fds=True)
        self.log_message("Оновлення завантажено. Закриваю програму для заміни файлів.")
        self.root.destroy()

    def _update_error(self, message):
        self.update_btn.configure(state="normal")
        self.status_var.set("Помилка оновлення")
        self.log_message(f"Помилка оновлення: {message}")
        messagebox.showerror("Не вдалося оновити", message)

    def run_backtest(self):
        path = filedialog.askopenfilename(
            title="Виберіть CSV з історичними свічками",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
        )
        if not path:
            return
        try:
            report = backtest_signals(pd.read_csv(path))
            messagebox.showinfo(
                "Історичний тест",
                f"Свічок: {report['candles']}\nСигналів: {report['signals']}\n"
                f"Правильний напрямок: {report['wins']}\nНеправильний: {report['losses']}\n"
                f"Точність напрямку: {report['accuracy']:.1f}%\n\n"
                "Спрощений тест наступної свічки, не симуляція Pocket Option payout, "
                "спреду, затримки чи ціни виконання."
            )
        except Exception as exc:
            messagebox.showerror("Помилка тесту", str(exc))

    def close(self):
        self.stop()
        if self._timer_after_id:
            self.root.after_cancel(self._timer_after_id)
            self._timer_after_id = None
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = SignalsApp(root)
    root.mainloop()
