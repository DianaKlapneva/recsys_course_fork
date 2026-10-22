import argparse
import logging
import random
import time
import uuid

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("simulator")


def get_all(base_url: str, path: str, params: dict | None = None) -> list[dict]:
    items = []
    offset = 0
    while True:
        p = dict(params or {})
        p.update({"limit": 100, "offset": offset})
        r = requests.get(f"{base_url}{path}", params=p, timeout=10)
        r.raise_for_status()
        data = r.json()
        batch = data["items"]
        items.extend(batch)
        if len(batch) < 100:
            break
        offset += 100
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--existing-users", type=int, default=5)
    ap.add_argument("--users", type=int, default=5)
    ap.add_argument("--events", type=int, default=30)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()

    rnd = random.Random(args.seed)


    existing = get_all(args.base_url, "/users")
    existing_ids = [u["user_id"] for u in existing]
    if args.existing_users > 0:
        existing_ids = rnd.sample(existing_ids, min(args.existing_users, len(existing_ids)))
    else:
        existing_ids = []


    new_ids = []
    for _ in range(args.users):
        r = requests.post(f"{args.base_url}/users", timeout=10)
        r.raise_for_status()
        new_ids.append(r.json()["user_id"])

    if not existing_ids and not new_ids:
        log.error("нет юзеров: и existing-users, и users равны 0")
        return


    all_items = get_all(args.base_url, "/items")
    available = [i["item_id"] for i in all_items if i["is_available"]]
    if not available:
        log.error("нет доступных айтемов")
        return

    use_new_next = bool(new_ids)
    for i in range(args.events):

        if new_ids and existing_ids:
            group = new_ids if use_new_next else existing_ids
            use_new_next = not use_new_next
        elif new_ids:
            group = new_ids
        else:
            group = existing_ids
        user_id = rnd.choice(group)

        item_id = rnd.choice(available) 

        rating = rnd.randint(1, 5)
        event_id = str(uuid.uuid4())

        payload = {"event_id": event_id, "user_id": user_id, "item_id": item_id, "rating": rating}
        try:
            r = requests.post(f"{args.base_url}/events", json=payload, timeout=10)
            log.info("user=%s item=%s rating=%d status=%d", user_id, item_id, rating, r.status_code)
        except requests.RequestException as e:
            log.error("network error, retry same uuid: %s", e)
            time.sleep(1)
            try:
                r = requests.post(f"{args.base_url}/events", json=payload, timeout=10)
                log.info("retry user=%s item=%s rating=%d status=%d",
                         user_id, item_id, rating, r.status_code)
            except requests.RequestException as e2:
                log.error("retry failed: %s", e2)

        time.sleep(args.interval)


if __name__ == "__main__":
    main()