"""Prints JSON lines like a C++/Rust controller would. A motor overheats at ~6 s."""

import json
import random
import sys

t0 = 1_760_000_000.0
for i in range(100 * 10):
    t = t0 + i / 100
    temp = 65 + max(0, i - 450) * 0.06 + random.gauss(0, 0.2)
    print(json.dumps({"channel": "/motor/3", "t": round(t, 3),
                      "data": {"temp_c": round(temp, 2), "current_a": round(4 + max(0, i - 450) * 0.004, 3)}}))
    if i % 10 == 0:
        print(json.dumps({"channel": "/controller", "t": round(t, 3), "data": {"loop_ms": round(random.gauss(1.0, 0.05), 3)}}))
sys.stdout.flush()
