// Optional offline cross-check, not part of the agent runtime. Count layouts
// directly by sweeping the floor. No determinants, sign rules or interpolation.
#include <iostream>
#include <memory>
#include <vector>

using namespace std;

int count_layouts(int h, int w, int k, const vector<bool>& blocked) {
    constexpr int mod = 1'000'000'007;
    if (k > h * w / 2) return 0;
    // One bit per column: the next cell in that column is already paired.
    // Each reachable mask stores the histogram up to k horizontal pairs.
    const int size = 1 << w;
    vector<unique_ptr<int[]>> dp(size);
    dp[0] = make_unique<int[]>(k + 1);
    dp[0][0] = 1;
    int flip = 0;  // Logical mask for storage index i is i XOR flip.
    for (int pos = 0; pos < h * w; ++pos) {
        const int c = pos % w, bit = 1 << c;
        if (blocked[pos]) {
            // Discard any earlier placement ending on this disabled cell.
            for (int i = 0; i < size; ++i)
                if ((i ^ flip) & bit) dp[i].reset();
            continue;
        }
        if (c + 1 < w && k) {
            // If both cells are free, also allow a horizontal placement.
            // Toggle both bits before the common one-bit transition below.
            const int pair_bits = 3 * bit;
            for (int base = flip & pair_bits; base < size; base += 4 * bit) {
                for (int i = base; i < base + bit; ++i) {
                    if (!dp[i]) continue;
                    auto& dest = dp[i ^ pair_bits];
                    if (!dest) dest = make_unique<int[]>(k + 1);
                    for (int j = 1; j <= k; ++j) {
                        int sum = dest[j] + dp[i][j - 1];
                        dest[j] = sum >= mod ? sum - mod : sum;
                    }
                }
            }
        }
        // Consume an occupied square or start a vertical pair on a free one.
        flip ^= bit;
    }
    // Only the empty frontier has no pending pairs below the last row.
    return dp[flip] ? dp[flip][k] : 0;
}

int main() {
    int h, w, k, n;
    while (cin >> h >> w >> k >> n) {
        if (h < 1 || h > 22 || w < 1 || w > 22 || k < 0 || n < 0 || n > h * w) return 1;
        vector<bool> blocked(h * w);
        for (int i = 0; i < n; ++i) {
            int r, c;
            if (!(cin >> r >> c) || r < 0 || r >= h || c < 0 || c >= w || blocked[r * w + c]) return 1;
            blocked[r * w + c] = true;
        }
        cout << count_layouts(h, w, k, blocked) << endl;
    }
}
