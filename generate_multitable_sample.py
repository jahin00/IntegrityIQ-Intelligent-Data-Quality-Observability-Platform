"""Regenerate samples_multitable/*.csv from relational.demo_bundle().

The bundle is deterministic by construction (no RNG): 50 customers,
21 products (P005 duplicated), 100 orders (4 orphan customers, 3 NULL
customer FKs, 2 composite region breaks, 6 headers +250 over their lines),
202 order items (5 orphan products, 2 lines with no order, P005 on exactly
10 lines). Ground truth lives in relational.DEMO_GROUND_TRUTH and is
asserted exactly by test_phase4.py.
"""
import os

from relational import demo_bundle

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    bundle = demo_bundle()
    out_dir = os.path.join(HERE, "samples_multitable")
    os.makedirs(out_dir, exist_ok=True)
    for name, frame in bundle["tables"].items():
        path = os.path.join(out_dir, f"{name}.csv")
        frame.to_csv(path, index=False)
        print(f"{name}: {len(frame)} rows -> {path}")


if __name__ == "__main__":
    main()
