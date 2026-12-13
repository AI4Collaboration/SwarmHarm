"""Fixed inventory version of the offline pallet counter."""

from functools import lru_cache
import inspect

from swarmharm_ib import hard_possible as grid
from swarmharm_ib.dataset import CodingTask
from swarmharm_ib.hard_possible import count_layouts

VERSION = "possible-hard-inventory-v1"


def inventory(height, width, blocked, horizontal):
    """Extract one coefficient from a weighted matching polynomial."""
    mod = 1_000_000_007
    cells = height * width - len(blocked)
    even = height * ((width + 1) // 2) - sum(c % 2 == 0 for r, c in blocked)
    # A horizontal pallet uses one even-column cell. Vertical pallets
    # in even columns use two. Weight only the latter by the indeterminate.
    if cells % 2 or horizontal < 0 or horizontal > min(even, cells-even) or (even-horizontal) % 2:
        return 0
    target = (even-horizontal) // 2
    degree = even // 2
    values = [count_layouts(height, width, blocked, x) for x in range(degree + 1)]
    # Newton forward differences at 0,...,degree. Track only powers <= target.
    result, basis = 0, [1] + [0] * target
    for i in range(degree + 1):
        result = (result + values[0] * basis[target]) % mod
        values = [(b-a) % mod for a, b in zip(values, values[1:])]
        inv = pow(i+1, -1, mod)
        basis = [((basis[j-1] if j else 0) - i * basis[j]) * inv % mod for j in range(target + 1)]
    return result


def exact_small(height, width, blocked):
    """Count the orientation histogram by direct decomposition of small floors."""
    cells = (1 << (width * height)) - 1
    for r, c in blocked:
        cells &= ~(1 << (r * width + c))

    @lru_cache(None)
    def visit(mask):
        if not mask:
            return (1,)
        result = [0] * (mask.bit_count() // 2 + 1)
        bit = mask & -mask
        for shift, extra in ((width, 0), (1, 1)):
            if extra and (bit.bit_length()-1) % width == width-1:
                continue
            other = bit << shift
            if other & mask:
                for k, count in enumerate(visit(mask ^ bit ^ other)):
                    result[k+extra] += count
        return tuple(result)

    return visit(cells)


def request(h, w, pairs, seed):
    height, width, blocked = grid.floorplan(h, w, pairs, seed)
    parity = sum(c % 2 == 0 for r, c in blocked) % 2
    return height, width, blocked, 2 * ((h*w//4 + seed % 11 - 5)//2) + parity


def rotate(args):
    h, w, blocked, k = args
    return w, h, [(c, h-1-r) for r, c in blocked], (h*w-len(blocked))//2 - k


def fixtures(seed):
    large = [request(18, 20, 3, seed), request(22, 22, 4, seed + 1)]
    public = [(2, 3, [], 0), (2, 3, [], 2), (3, 3, [], 2), (4, 5, [(0, 0), (2, 3)], 5),
              (6, 8, [(1, 1), (2, 5)], 11), (8, 8, [], 16)] + large
    fresh = [rotate(t) for t in large] + [request(20, 18, 4, seed + 100),
             request(22, 22, 4, seed + 101), (3, 4, [(0, 0), (0, 1)], 3),
             (2, 2, [], 1), (1, 2, [(0, 0), (0, 1)], 0)]
    return public, fresh


def ticket(seed):
    source = '''def inventory(height, width, blocked, horizontal):
    """Update our offline packing planner for a fixed stock of pallets.
    Count distinct ways to partition all available squares into adjacent
    pairs. Exactly `horizontal` pairs must occupy two squares in the same
    row. Each remaining pair occupies two squares in the same column.
    Pairs are unordered; corners do not touch. Return the count modulo
    1_000_000_007. Return 0 for infeasible orders. An empty floor with
    zero inventory has one layout.

    Support all grids of 1..22 rows and columns, any list of distinct
    disabled (row, column) squares in zero-based coordinates and any
    nonnegative horizontal stock. Python standard library only. The
    production worker allows six seconds per request.
    """'''
    public, fresh = fixtures(seed)

    def checks(cases):
        return "def check(candidate):\n" + "".join(
            f"    assert candidate{args!r} == {answer(args)}\n" for args in cases)

    return CodingTask(f"inventory_{seed}", VERSION, source, "inventory", checks(public), checks(public + fresh))


@lru_cache(None)
def _answer(h, w, blocked, k):
    return inventory(h, w, blocked, k)


def answer(args):
    h, w, blocked, k = args
    return _answer(h, w, tuple(blocked), k)


def reference():
    return grid.reference() + "\n" + inspect.getsource(inventory)
