import Foundation

// Cloud puffs of a step before projection (#1162): the web's `cloudCandidates`, `mergeBlocks` and
// `cloudPuffs` (`layers/clouds.ts`), line for line. Cells whose level lies under the model ground are
// lifted just above it, one puff per column; over the cap, cells of one level merge into one larger
// puff per block of b x b lattice cells, cloud at or above FL100 first, never dropped. Mirrors the
// Android `A3DClouds.kt`; the three clients must give the puffs of `puffs.expected.json`.

nonisolated enum A3DCloudRules {
    /// Puffs below this height (m MSL, FL100) merge only if merging the higher ones is not enough.
    static let lowKeepM = 3048.0
    /// Largest merge block, lattice cells a side.
    static let maxMerge = 4
    /// A lifted puff's height above the model ground, and the least any puff keeps after its jitter.
    static let groundClearanceM = 150.0
}

/// One puff candidate: a drawn cell, or a lifted column (`l` = the level count).
nonisolated struct A3DCloudCandidate {
    var l, i, j: Int
    /// 0 below `lowKeepM`, 1 at or above.
    var tier: Int
    /// Cloud cells it stands for (a lifted column: every buried one).
    var w: Int
    var la, lo, jl, jo, jh, lowB, upB, c, grey: Double
    var ice: Bool
}

/// The puffs of a step: one per merge group, in first-seen order.
nonisolated struct A3DCloudPuffs {
    /// Per puff: lat, lon, height m (jittered, the mean of its members; a merged one spread within its block).
    var at: [Double] = []
    var cover: [Double] = []
    var grey: [Double] = []
    /// Square root of the cells merged: the size factor and the box side in cells.
    var span: [Double] = []
    var icy: [Bool] = []
    /// Per puff: lat, lon, lower bound m, upper bound m (cell centres, unjittered).
    var box: [Double] = []
    var cellCount = 0
    var blocks = (low: 1, high: 1)
    var count: Int { cover.count }
}

nonisolated enum A3DClouds {
    /// Every candidate, in level then cell order, lifted columns last (web `cloudCandidates`).
    static func candidates(_ s: A3DStepData, cloudMin: Float) -> [A3DCloudCandidate] {
        let g = s.grid, w = g.nlon, nl = s.cloudLevels.count
        let nCol = g.nlat * w
        var out: [A3DCloudCandidate] = []
        var buried = [Int](repeating: 0, count: nCol)
        var bCover = [Double](repeating: 0, count: nCol)
        var bIce = [Bool](repeating: false, count: nCol)
        var bShade = [Double](repeating: .nan, count: nCol)
        func push(_ l: Int, _ i: Int, _ j: Int, _ wt: Int, _ jh: Double, _ lowB: Double, _ upB: Double,
                  _ c: Double, _ grey: Double, _ ice: Bool) {
            let la = g.lat0 + Double(i) * g.dlat, lo = g.lon0 + Double(j) * g.dlon
            out.append(A3DCloudCandidate(
                l: l, i: i, j: j, tier: jh < A3DCloudRules.lowKeepM ? 0 : 1, w: wt, la: la, lo: lo,
                jl: la + (a3dHash(Double(i + l * 7), Double(j)) - 0.5) * g.dlat,
                jo: lo + (a3dHash(Double(j), Double(i + l * 3)) - 0.5) * g.dlon,
                jh: jh, lowB: lowB, upB: upB, c: c, grey: grey, ice: ice
            ))
        }
        for l in 0..<nl {
            let gh = s.cloudGh[l], cc = s.cloudCc[l], ph = s.cloudPhase[l], sh = s.cloudShade[l]
            let below: [Float]? = l > 0 ? s.cloudGh[l - 1] : nil
            let above: [Float]? = l < nl - 1 ? s.cloudGh[l + 1] : nil
            for i in 0..<g.nlat {
                for j in 0..<w {
                    let q = i * w + j
                    let c = cc[q]
                    if !(c >= cloudMin) { continue }
                    let hh = Double(gh[q])
                    if hh.isNaN { continue }
                    var ice = false
                    if let ph { let v = ph[q]; ice = !v.isNaN && (Int(v) & (1 << 2)) != 0 }
                    // No `zs` (older steps) or nodata: no lift and no clearance, as before #1162.
                    let z = s.zs.map { Double($0[q]) } ?? .nan
                    let shadeV = sh.map { Double($0[q]) } ?? .nan
                    if hh < z {
                        buried[q] += 1
                        bCover[q] = max(bCover[q], Double(c))
                        bIce[q] = bIce[q] || ice
                        if !shadeV.isNaN { bShade[q] = shadeV }
                        continue
                    }
                    var lowB: Double
                    if let below { lowB = (hh + Double(below[q])) / 2 } else { lowB = hh - ((above.map { Double($0[q]) } ?? (hh + 600)) - hh) / 2 }
                    var upB: Double
                    if let above { upB = (hh + Double(above[q])) / 2 } else { upB = hh + (hh - (below.map { Double($0[q]) } ?? (hh - 600))) / 2 }
                    var jh = hh + (a3dHash(Double(q), Double(l)) - 0.5) * (upB - lowB) * 0.6
                    if !z.isNaN {
                        lowB = max(lowB, z); jh = max(jh, z + A3DCloudRules.groundClearanceM)
                        upB = max(upB, z + 2 * A3DCloudRules.groundClearanceM) // the box holds the raised puff
                    }
                    push(l, i, j, 1, jh, lowB, upB, Double(c), A3DStyle.greyOf(shadeV, jh), ice)
                }
            }
        }
        for q in 0..<nCol where buried[q] > 0 {
            let z = Double(s.zs![q])
            let jh = z + A3DCloudRules.groundClearanceM
            push(nl, q / w, q % w, buried[q], jh, z, z + 2 * A3DCloudRules.groundClearanceM, bCover[q],
                 A3DStyle.greyOf(bShade[q], jh), bIce[q])
        }
        return out
    }

    private static func key(_ c: A3DCloudCandidate, _ b: Int, _ nl: Int, _ g: A3DGrid) -> Int {
        ((c.tier * (nl + 1) + c.l) * g.nlat + c.i / b) * g.nlon + c.j / b
    }

    /// Block sizes that fit `max` puffs: the high tier grows first, then the low one, then both
    /// together; last, the high tier goes back to its smallest block that fits (web `mergeBlocks`).
    static func mergeBlocks(_ d: [A3DCloudCandidate], _ nl: Int, _ g: A3DGrid, max: Int) -> (low: Int, high: Int) {
        var memo: [Int: Int] = [:]
        func groups(_ tier: Int, _ b: Int) -> Int {
            if let v = memo[tier * 100 + b] { return v }
            var seen = Set<Int>()
            for c in d where c.tier == tier { seen.insert(key(c, b, nl, g)) }
            memo[tier * 100 + b] = seen.count
            return seen.count
        }
        var low = 1, high = 1
        while groups(0, low) + groups(1, high) > max && high < A3DCloudRules.maxMerge { high += 1 }
        while groups(0, low) + groups(1, high) > max && low < A3DCloudRules.maxMerge { low += 1 }
        // Still over: both grow together, so the cap is a hard bound, until one block spans the lattice.
        let span = Swift.max(g.nlat, g.nlon)
        while groups(0, low) + groups(1, high) > max && low < span { low += 1; high += 1 }
        // Growing the low tier frees far more puffs than were missing: the room goes back to the high tier.
        for b in 1..<Swift.max(2, high) where b < high && groups(0, low) + groups(1, b) <= max { high = b; break }
        return (low, high)
    }

    /// The candidates grouped into puffs under the cap (web `cloudPuffs`).
    static func puffs(_ s: A3DStepData, cloudMin: Float, max: Int = A3DStyle.maxPuffs) -> A3DCloudPuffs {
        let g = s.grid, nl = s.cloudLevels.count
        let d = candidates(s, cloudMin: cloudMin)
        let b = mergeBlocks(d, nl, g, max: max)
        var index: [Int: Int] = [:]
        var sum: [Double] = [], members: [Int] = [], icy: [Bool] = [], first: [A3DCloudCandidate] = []
        var out = A3DCloudPuffs()
        out.blocks = b
        for c in d {
            let k = key(c, c.tier == 1 ? b.high : b.low, nl, g)
            let gi: Int
            if let x = index[k] { gi = x } else {
                gi = members.count
                index[k] = gi
                sum.append(contentsOf: [Double](repeating: 0, count: 9)); members.append(0); icy.append(false); first.append(c)
            }
            let o = gi * 9
            sum[o] += c.jl; sum[o + 1] += c.jo; sum[o + 2] += c.jh; sum[o + 3] += c.la; sum[o + 4] += c.lo
            sum[o + 5] += c.lowB; sum[o + 6] += c.upB; sum[o + 7] += c.c; sum[o + 8] += c.grey
            members[gi] += 1
            icy[gi] = icy[gi] || c.ice
            out.cellCount += c.w
        }
        for gi in 0..<members.count {
            let o = gi * 9, m = Double(members[gi])
            var la = sum[o] / m, lo = sum[o + 1] / m
            if members[gi] > 1 {
                // The mean of the members' jitter is near the block centre, so merged puffs would stand in
                // a grid: move each by up to ±(b - 1) / 2 cells.
                let c = first[gi], s = c.tier == 1 ? b.high : b.low
                let bi = c.i / s, bj = c.j / s
                la += (a3dHash(Double(bi + c.l * 7 + 500), Double(bj)) - 0.5) * Double(s - 1) * g.dlat
                lo += (a3dHash(Double(bj + 500), Double(bi + c.l * 3)) - 0.5) * Double(s - 1) * g.dlon
            }
            out.at.append(contentsOf: [la, lo, sum[o + 2] / m])
            out.cover.append(sum[o + 7] / m)
            out.grey.append(sum[o + 8] / m)
            out.span.append(m.squareRoot())
            out.box.append(contentsOf: [sum[o + 3] / m, sum[o + 4] / m, sum[o + 5] / m, sum[o + 6] / m])
        }
        out.icy = icy
        return out
    }
}
