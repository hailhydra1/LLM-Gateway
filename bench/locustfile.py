"""Locust load test for the gateway's overhead.

Point it at a gateway whose `mock` provider has a fixed delay (MOCK_LATENCY_S=0.3), with the
cache off and a rate limit high enough not to interfere. Each simulated user sends exactly one
request per second, so `-u N` means N requests/second (provided the gateway keeps up).

    GATEWAY_API_KEY=gw-... locust -f bench/locustfile.py --host http://localhost:8000

Use 127.0.0.1, not localhost: on Windows each new connection first tries IPv6 and waits ~2 s.
`bench/run_load.py` drives this for a series of steps and writes BENCHMARKS.md.
"""

import os
import random

import gevent
from locust import FastHttpUser, constant_throughput, task

BODY = {"model": "mock", "messages": [{"role": "user", "content": "ping"}]}


class ChatUser(FastHttpUser):
    wait_time = constant_throughput(1)

    def on_start(self) -> None:
        # Users spawned together would all fire in the same instant every second (a burst of N
        # requests, then silence). A random offset spreads them over the second instead.
        gevent.sleep(random.random())
        self.headers = {"authorization": f"Bearer {os.environ['GATEWAY_API_KEY']}"}

    @task
    def chat(self) -> None:
        self.client.post("/v1/chat/completions", json=BODY, headers=self.headers, name="chat")
