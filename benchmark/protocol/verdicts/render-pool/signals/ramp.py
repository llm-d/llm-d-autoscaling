#!/usr/bin/env python3
"""Closed-loop ramp against one vLLM render server, next to what its metrics read.

    ramp.py --url http://localhost:8100 --model MODEL [--clients 1,2,8,16,32] [--seconds 12] [--words 6000]

Start the server first, once for each worker count:

    vllm launch render MODEL --port 8100 --renderer-num-workers N

In each step a fixed number of clients sends render requests back to back, each
with a prompt of --words random words. The step prints one Markdown row:
renders per second and latency as the clients saw them, then two increases per
second from the server's /metrics: process_cpu_seconds_total (cores used) and
http_request_duration_seconds_sum (renders in progress).

The clients need CPU too. Run them on other cores than the server, or read only
the differences between rows. Needs aiohttp, which vLLM installs.
"""

import argparse
import asyncio
import random
import re
import sys
import time

import aiohttp

RENDER = "/v1/completions/render"
CPU = re.compile(r"^process_cpu_seconds_total (\S+)$", re.M)
DURATION = re.compile(rf'^http_request_duration_seconds_sum\{{handler="{RENDER}",method="POST"\}} (\S+)$', re.M)


def make_prompts(words, count=64):
    rng = random.Random(1)
    letters = "abcdefghijklmnopqrstuvwxyz"
    vocabulary = ["".join(rng.choices(letters, k=rng.randint(3, 9))) for _ in range(4000)]
    return [" ".join(rng.choices(vocabulary, k=words)) for _ in range(count)]


async def render(session, args, prompt):
    async with session.post(args.url + RENDER, json={"model": args.model, "prompt": prompt}) as response:
        response.raise_for_status()
        return await response.json()


async def counters(session, args):
    async with session.get(args.url + "/metrics") as response:
        text = await response.text()
    cpu, duration = CPU.search(text), DURATION.search(text)
    if not cpu or not duration:
        sys.exit(f"{args.url}/metrics has no process_cpu_seconds_total or no duration sum for {RENDER}")
    return time.time(), float(cpu[1]), float(duration[1])


async def step(session, args, prompts, clients):
    latencies = []
    before = await counters(session, args)
    end = before[0] + args.seconds

    async def client(turn):
        while (start := time.time()) < end:
            await render(session, args, prompts[turn % len(prompts)])
            latencies.append(time.time() - start)
            turn += 1

    await asyncio.gather(*(client(i) for i in range(clients)))
    after = await counters(session, args)

    elapsed = after[0] - before[0]
    latencies.sort()
    p50, p99 = (latencies[int(len(latencies) * q)] * 1000 for q in (0.5, 0.99))
    cores, in_progress = ((b - a) / elapsed for a, b in zip(before[1:], after[1:]))
    print(f"| {clients} | {len(latencies) / elapsed:.1f} | {p50:.0f} | {p99:.0f} | {cores:.2f} | {in_progress:.1f} |",
          flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--clients", default="1,2,8,16,32")
    parser.add_argument("--seconds", type=float, default=12)
    parser.add_argument("--words", type=int, default=6000)
    args = parser.parse_args()

    prompts = make_prompts(args.words)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as session:
        first = await render(session, args, prompts[0])
        print(f"{len(first[0]['token_ids'])} tokens in the first prompt\n")
        print("| Clients | Renders/s | p50 ms | p99 ms | Cores used | Renders in progress |")
        print("|---:|---:|---:|---:|---:|---:|")
        for clients in map(int, args.clients.split(",")):
            await step(session, args, prompts, clients)


if __name__ == "__main__":
    asyncio.run(main())
