"""Creates app/samples/sample_orders.csv: synthetic shop orders with deliberate data problems.

No real customers, companies or transactions are involved. Run: python scripts/make_sample.py
"""

from __future__ import annotations

import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

PRODUCTS = {
    "Electronics": [
        ("Wireless headphones", 79.0),
        ("Desk lamp", 34.5),
        ("Smart plug", 19.9),
        ("Webcam", 58.0),
    ],
    "Home": [("Cotton towel", 12.5), ("Ceramic mug", 9.8), ("Throw pillow", 21.0), ("Wall clock", 27.4)],
    "Sports": [("Yoga mat", 25.0), ("Water bottle", 14.9), ("Running belt", 18.5), ("Jump rope", 11.0)],
    "Books": [("Cookbook", 24.0), ("Travel guide", 17.5), ("Notebook set", 8.9)],
}
REGIONS = [("North", 0.34), ("South", 0.27), ("East", 0.22), ("West", 0.17)]
CHANNELS = [("Online", 0.62), ("Store", 0.28), ("Phone", 0.10)]


def pick(rng: random.Random, options: list[tuple[str, float]]) -> str:
    return rng.choices([o for o, _ in options], [w for _, w in options])[0]


def main() -> None:
    rng = random.Random(20260)
    rows: list[list[object]] = []
    day, number = date(2025, 1, 1), 10001
    while day <= date(2025, 12, 31):
        progress = (day - date(2025, 1, 1)).days / 364
        season = (
            1
            + 0.35 * progress
            + (0.45 if day.month in (11, 12) else 0)
            + 0.08 * math.sin(day.toordinal() / 9)
        )
        for _ in range(max(0, round(rng.gauss(3.2 * season, 1.1)))):
            category = rng.choices(list(PRODUCTS), [0.38, 0.26, 0.21, 0.15])[0]
            product, price = rng.choice(PRODUCTS[category])
            quantity = rng.choices([1, 2, 3, 4, 5], [0.5, 0.25, 0.13, 0.08, 0.04])[0]
            discount = rng.choices([0, 5, 10, 15, 20], [0.6, 0.12, 0.14, 0.08, 0.06])[0]
            revenue = round(price * quantity * (1 - discount / 100), 2)
            rating: object = rng.choices([1, 2, 3, 4, 5], [0.03, 0.06, 0.16, 0.4, 0.35])[0]
            rows.append([f"ORD-{number}", day.isoformat(), pick(rng, REGIONS), pick(rng, CHANNELS), category, product,
                         quantity, price, discount, revenue, rating])  # fmt: skip
            number += 1
        day += timedelta(days=1)
    for row in rng.sample(rows, 60):
        row[10] = ""  # customers who did not rate
    for row in rng.sample(rows, 24):
        row[2] = ""
    for row in rng.sample(rows, 12):
        row[2] = str(row[2]).lower() + " " if row[2] else ""
    for row in rng.sample(rows, 9):
        row[3] = "N/A"
    for row in rng.sample(rows, 4):  # bulk orders: unusual but plausible
        row[6] = rng.randint(60, 140)
        row[9] = round(float(str(row[7])) * int(str(row[6])) * (1 - int(str(row[8])) / 100), 2)
    for row in rng.sample(rows, 15):
        rows.insert(rows.index(row) + 1, list(row))
    target = Path(__file__).resolve().parent.parent / "app" / "samples" / "sample_orders.csv"
    with target.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["order_id", "order_date", "region", "channel", "category", "product", "quantity", "unit_price",
                         "discount_percent", "revenue", "rating"])  # fmt: skip
        writer.writerows(rows)
    print(f"{len(rows)} rows written to {target}")


if __name__ == "__main__":
    main()
