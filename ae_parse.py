"""Parses the raw card text scraped from aliexpress.ru into the store's product format."""
import os
import re

RUB_TO_UZS = float(os.environ.get("RUB_TO_UZS", 160))  # approximate; adjust as needed

PRICE = re.compile(r"^([\d\s\xa0]+(?:[.,]\d+)?)\s*([^\d\s|]+)$")
DISCOUNT = re.compile(r"^-(\d+)%$")
RATING = re.compile(r"^\d(?:[.,]\d)?$")
SOLD = re.compile(r"^([\d\s\xa0]+)\s*(?:купили|купил|продано)", re.I)
DELIVERY = re.compile(r"(дней|день|дня|доставка|бесплатно)", re.I)
NOISE = ("Управляйте рекомендациями", "Скрывайте неподходящие")
COUPON = re.compile(r"^[\d\s\xa0.,]+\S*\s*с купоном", re.I)  # "1 262 ₽ с купоном": promo line, not the title


def _num(text):
    return float(re.sub(r"[\s\xa0]", "", text).replace(",", "."))


def uzs(v, cur="RUB"):
    """Prices already in UZS (the site serves them for the Uzbekistan region) are kept as shown."""
    return round(v if "UZS" in cur else v * RUB_TO_UZS, 2)


def delivery(s, cur="RUB"):
    """'до 14 дней, от 73 270.97 UZS' -> '14d, from 73270.97' (store format: '14d, free' | '14d, from N')."""
    if not s:
        return ""
    days = re.search(r"(\d+)\s*дн", s)
    days = days.group(1) if days else "14"
    m = re.search(r"от\s*([\d\s\xa0]+(?:[.,]\d+)?)", s)
    if m:
        return f"{days}d, from {uzs(_num(m.group(1)), cur):.2f}"
    return f"{days}d, free"


def parse_item(url, text, image):
    """Returns a store product dict, or None if the card has no title/price."""
    idm = re.search(r"/item/(\d+)", url)
    if not idm:
        return None
    parts = [p.strip() for p in text.split(" | ")]
    parts = [p for p in parts if p and not p.startswith(NOISE)]
    title = rating = sold = disc = deliv = None
    prices = []
    cur = "RUB"
    for part in parts:
        if COUPON.match(part):
            continue
        if m := SOLD.match(part):
            sold = int(re.sub(r"\D", "", m.group(1)))
        elif m := PRICE.match(part):
            prices.append(_num(m.group(1)))
            cur = m.group(2)
        elif m := DISCOUNT.match(part):
            disc = int(m.group(1))
        elif RATING.match(part):
            rating = float(part.replace(",", "."))
        elif DELIVERY.search(part) and len(part) < 60:
            deliv = part
        elif title is None:
            title = part
    if not title or not prices:
        return None
    price = min(prices)
    old = max(prices) if len(prices) > 1 else 0
    return {
        "id": idm.group(1), "title": title, "price": uzs(price, cur),
        "old": uzs(old, cur) if old > price else 0, "off": disc or 0,
        "rate": rating or 0, "sold": sold or 0, "del": delivery(deliv, cur),
        "img": image or "", "url": url.split("?")[0],
    }
