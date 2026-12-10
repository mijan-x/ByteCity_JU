"""Run N copies of a night concurrently: python tests/load_nights.py docs/Night_Watch_Night_0.json 25 [BASE_URL]"""
import asyncio, sys, time, io, contextlib, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay_night

async def main(path, n, base):
    t0 = time.monotonic()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = await asyncio.gather(*(replay_night.main(path, base) for _ in range(n)))
    print(f"{n} concurrent nights, {sum(res)} failing deliveries, {time.monotonic()-t0:.1f}s")
    return sum(res)

sys.exit(1 if asyncio.run(main(sys.argv[1], int(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8000")) else 0)
