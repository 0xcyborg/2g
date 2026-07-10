#!/usr/bin/env python3

import os
import requests
import time
from dotenv import load_dotenv

load_dotenv()

DOMAIN = os.getenv("DUCKDNS_DOMAIN", "g21")
TOKEN = os.getenv("DUCKDNS_TOKEN")

UPDATE_URL = (
    f"https://www.duckdns.org/update"
    f"?domains={DOMAIN}&token={TOKEN}&ip="
)

CHECK_INTERVAL = 300  # 5 minutes

last_result = None

while True:
    try:
        r = requests.get(UPDATE_URL, timeout=10)
        result = r.text.strip()

        if result != last_result:
            print(result)
            last_result = result

    except Exception as e:
        print("Error:", e)

    time.sleep(CHECK_INTERVAL)