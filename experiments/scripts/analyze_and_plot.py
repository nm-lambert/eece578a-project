import csv
import math
import os
import statistics

import cairo

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_DIR = os.path.join(ROOT_DIR, "results")
PLOTS_DIR = os.path.join(RESULTS_DIR, "plots")

# Analysis modes in display order
MODES = ["ander", "cxt", "fspta-ander", "fspta-dda"]
MODE_LABELS = {
    "ander": "Andersen",
    "cxt": "ContextDDA",
    "fspta-ander": "FSPTA (Ander AUX)",
    "fspta-dda": "FSPTA (DDA AUX)",
}
MODE_COLORS = {
    "ander": (0.29, 0.49, 0.72),
    "cxt": (0.90, 0.52, 0.16),
    "fspta-ander": (0.33, 0.66, 0.41),
    "fspta-dda": (0.77, 0.25, 0.30),
}


def as_float(val):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except ValueError:
        return None


def as_int(val):
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except ValueError:
        return None


def read_csv_rows(path):
    with open(path, "r", newline="") as f:
        return list(csv.DictReader(f))


def write_csv_rows(path, fieldnames, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def geomean(vals):
    pos = [v for v in vals if v is not None and v > 0.0 and math.isfinite(v)]
    if not pos:
        return None
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def safe_ratio(num, den):
    if num is None or den is None or den <= 0.0 or num <= 0.0:
        return None
    return num / den


def summarize_ratios(ratios):
    valid = sorted(r for r in ratios if r is not None and r > 0.0 and math.isfinite(r))
    if not valid:
        return {"n": 0, "geomean": None, "median": None, "min": None, "max": None}
    n = len(valid)
    return {
        "n": n,
        "geomean": round(math.exp(sum(math.log(r) for r in valid) / n), 4),
        "median": round(statistics.median(valid), 4),
        "min": round(valid[0], 4),
        "max": round(valid[-1], 4),
    }


def group_records(flat_rows):
    grouped = {}
    order = []
    for row in flat_rows:
        key = (row["suite"], row["name"])
        if key not in grouped:
            grouped[key] = {"suite": row["suite"], "name": row["name"], "modes": {}, "meta": row}
            order.append(key)
        grouped[key]["modes"][row["mode"]] = row
    return [grouped[k] for k in order]


def summarize_llvm_suite(llvm_records):
    comparisons = [
        ("fspta-dda", "fspta-ander"),
        ("fspta-dda", "ander"),
        ("fspta-dda", "cxt"),
        ("fspta-ander", "ander"),
        ("cxt", "ander"),
    ]
    metrics = [
        "total_time_us",
        "aux_time_us",
        "solve_time_us",
        "peak_rss_mb",
        "avg_queried_pts_size",
        "avg_load_store_pts_size",
        "avg_toplvl_pts_size",
        "no_alias_fraction",
        "num_singleton_stores",
        "num_strong_update_stores",
    ]

    ratio_rows = []
    per_bench_rows = []
    for num_m, den_m in comparisons:
        ckey = f"{num_m}_over_{den_m}"
        for metric in metrics:
            ratios = []
            for r in llvm_records:
                bname = f"{r['suite']}/{r['name']}"
                mn = r["modes"].get(num_m, {})
                md = r["modes"].get(den_m, {})
                if mn.get("status") != "ok" or md.get("status") != "ok":
                    continue
                rat = safe_ratio(as_float(mn.get(metric)), as_float(md.get(metric)))
                if rat is not None:
                    ratios.append(rat)
                    per_bench_rows.append(
                        {"comparison": ckey, "benchmark": bname, "metric": metric, "ratio": round(rat, 4)}
                    )
            s = summarize_ratios(ratios)
            ratio_rows.append({"comparison": ckey, "metric": metric, **s})

    overhead_rows = []
    for m in MODES:
        bc_rats = []
        nat_rats = []
        for r in llvm_records:
            md = r["modes"].get(m, {})
            if md.get("status") != "ok":
                continue
            tot = as_float(md.get("total_time_us"))
            bc_us = as_float(r["meta"].get("o3_bitcode_compile_us"))
            nat_us = as_float(r["meta"].get("o3_compile_time_us"))
            if tot is not None and bc_us and bc_us > 0:
                bc_rats.append(tot / bc_us)
            if tot is not None and nat_us and nat_us > 0:
                nat_rats.append(tot / nat_us)
        overhead_rows.append({"mode": m, "baseline": "o3_bitcode_compile", **summarize_ratios(bc_rats)})
        overhead_rows.append({"mode": m, "baseline": "o3_native_compile", **summarize_ratios(nat_rats)})

    var_rows = []
    for m in MODES:
        cvs_total, cvs_aux, cvs_solve, rss_spans = [], [], [], []
        for r in llvm_records:
            md = r["modes"].get(m, {})
            if md.get("status") != "ok":
                continue
            n_tr = as_int(md.get("total_time_us_n")) or 0
            if n_tr >= 2:
                cvs_total.append(as_float(md.get("total_time_us_cv_pct")))
                cvs_aux.append(as_float(md.get("aux_time_us_cv_pct")))
                cvs_solve.append(as_float(md.get("solve_time_us_cv_pct")))
                rmax = as_float(md.get("peak_rss_mb_max"))
                rmin = as_float(md.get("peak_rss_mb_min"))
                if rmax is not None and rmin is not None:
                    rss_spans.append(rmax - rmin)
        var_rows.append({
            "mode": m,
            "n_benchmarks": len(cvs_total),
            "total_time_cv_pct_median": round(statistics.median(cvs_total), 3) if cvs_total else "",
            "total_time_cv_pct_max": round(max(cvs_total), 3) if cvs_total else "",
            "aux_time_cv_pct_median": round(statistics.median(cvs_aux), 3) if cvs_aux else "",
            "solve_time_cv_pct_median": round(statistics.median(cvs_solve), 3) if cvs_solve else "",
            "peak_rss_span_mb_max": round(max(rss_spans), 4) if rss_spans else "",
        })

    return ratio_rows, per_bench_rows, overhead_rows, var_rows


def summarize_ptaben(ptaben_records):
    suites = sorted({r["suite"] for r in ptaben_records})
    comparisons = [
        ("fspta-dda", "fspta-ander"),
        ("fspta-dda", "ander"),
        ("fspta-dda", "cxt"),
        ("fspta-ander", "ander"),
        ("cxt", "ander"),
    ]
    metrics = [
        "total_time_us",
        "aux_time_us",
        "solve_time_us",
        "peak_rss_mb",
        "avg_queried_pts_size",
        "avg_load_store_pts_size",
        "avg_toplvl_pts_size",
        "no_alias_fraction",
        "num_strong_update_stores",
    ]

    ratio_rows = []
    count_rows = []
    ptaben_plot_map = {}
    ptaben_count_map = {}

    def compute_for_subset(scope_name, sub):
        err_by_mode = {m: sum(1 for r in sub if r["modes"].get(m, {}).get("status") != "ok") for m in MODES}
        ptaben_plot_map[scope_name] = {}
        ptaben_count_map[scope_name] = {}
        for num_m, den_m in comparisons:
            ckey = f"{num_m}_over_{den_m}"
            ptaben_plot_map[scope_name][ckey] = {}
            for metric in metrics:
                rats = []
                for r in sub:
                    mn = r["modes"].get(num_m, {})
                    md = r["modes"].get(den_m, {})
                    if mn.get("status") != "ok" or md.get("status") != "ok":
                        continue
                    rat = safe_ratio(as_float(mn.get(metric)), as_float(md.get(metric)))
                    if rat is not None:
                        rats.append(rat)
                s = summarize_ratios(rats)
                ptaben_plot_map[scope_name][ckey][metric] = s
                ratio_rows.append({"scope": scope_name, "comparison": ckey, "metric": metric, **s})

            pts_better = pts_same = pts_worse = 0
            na_better = na_same = na_worse = 0
            for r in sub:
                mn = r["modes"].get(num_m, {})
                md = r["modes"].get(den_m, {})
                if mn.get("status") != "ok" or md.get("status") != "ok":
                    continue
                pn = as_float(mn.get("avg_queried_pts_size")) or 0.0
                pd = as_float(md.get("avg_queried_pts_size")) or 0.0
                if pn < pd - 1e-6:
                    pts_better += 1
                elif pn > pd + 1e-6:
                    pts_worse += 1
                else:
                    pts_same += 1
                nn = as_float(mn.get("no_alias_fraction")) or 0.0
                nd = as_float(md.get("no_alias_fraction")) or 0.0
                if nn > nd + 1e-6:
                    na_better += 1
                elif nn < nd - 1e-6:
                    na_worse += 1
                else:
                    na_same += 1

            crow = {
                "scope": scope_name,
                "comparison": ckey,
                "total_cases": len(sub),
                "errors_num": err_by_mode[num_m],
                "errors_den": err_by_mode[den_m],
                "avg_queried_pts_smaller": pts_better,
                "avg_queried_pts_equal": pts_same,
                "avg_queried_pts_larger": pts_worse,
                "no_alias_higher": na_better,
                "no_alias_equal": na_same,
                "no_alias_lower": na_worse,
            }
            count_rows.append(crow)
            ptaben_count_map[scope_name][ckey] = crow
    for s in suites:
        compute_for_subset(s, [r for r in ptaben_records if r["suite"] == s])
    compute_for_subset("Overall", ptaben_records)
    var_rows = []
    for m in MODES:
        cvs = []
        for r in ptaben_records:
            md = r["modes"].get(m, {})
            if md.get("status") == "ok" and (as_int(md.get("total_time_us_n")) or 0) >= 2:
                cv = as_float(md.get("total_time_us_cv_pct"))
                if cv is not None:
                    cvs.append(cv)
        cvs_sorted = sorted(cvs)
        var_rows.append({
            "mode": m,
            "n_cases": len(cvs),
            "total_time_cv_pct_median": round(statistics.median(cvs), 3) if cvs else "",
            "total_time_cv_pct_p90": round(cvs_sorted[int(0.9 * len(cvs_sorted))], 3) if cvs_sorted else "",
            "total_time_cv_pct_max": round(max(cvs), 3) if cvs else "",
        })
    return ratio_rows, count_rows, var_rows, suites, ptaben_plot_map, ptaben_count_map


def draw_text(ctx, x, y, text, size=12, bold=False, color=(0.12, 0.12, 0.14), align="left", angle=0.0):
    ctx.save()
    ctx.select_font_face(
        "Sans",
        cairo.FONT_SLANT_NORMAL,
        cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL,
    )
    ctx.set_font_size(size)
    ctx.set_source_rgb(*color)
    ext = ctx.text_extents(text)
    ctx.translate(x, y)
    if angle != 0.0:
        ctx.rotate(angle)
    dx = 0.0
    if align == "center":
        dx = -ext.width / 2.0 - ext.x_bearing
    elif align == "right":
        dx = -ext.width - ext.x_bearing
    ctx.move_to(dx, 0)
    ctx.show_text(text)
    ctx.restore()


def plot_grouped_bars(
    out_path,
    title,
    subtitle,
    ylabel,
    categories,
    series_vals,
    series_keys=None,
    series_labels=None,
    series_colors=None,
    series_err=None,
    log_scale=False,
    y_min=0.0,
    y_max=None,
    ref_line=None,
    annotate_missing=True,
    width=1480,
    height=680,
    annotate_bars=False,
):
    keys = series_keys or MODES
    labels = series_labels or MODE_LABELS
    colors = series_colors or MODE_COLORS

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(1.0, 1.0, 1.0)
    ctx.paint()

    left, right, top, bottom = 95, 40, 88, 130
    plot_w = width - left - right
    plot_h = height - top - bottom

    draw_text(ctx, left, 32, title, size=19, bold=True)
    draw_text(ctx, left, 54, subtitle, size=12.5, color=(0.35, 0.35, 0.40))

    legend_y = 72
    lx = width - right - len(keys) * 140
    for idx, k in enumerate(keys):
        bx = lx + idx * 140
        ctx.set_source_rgb(*colors[k])
        ctx.rectangle(bx, legend_y, 14, 14)
        ctx.fill()
        draw_text(ctx, bx + 20, legend_y + 12, labels[k], size=11)

    all_vals = []
    for k in keys:
        for v in series_vals[k]:
            if v is not None and (not log_scale or v > 0):
                all_vals.append(v)
    if not all_vals:
        all_vals = [1.0]

    if log_scale:
        min_pos = min(all_vals)
        max_pos = max(all_vals)
        lo_exp = math.floor(math.log10(min_pos))
        hi_exp = math.ceil(math.log10(max_pos * 1.35))
        if hi_exp <= lo_exp:
            hi_exp = lo_exp + 1

        def y_map(v):
            lv = math.log10(max(v, 10 ** lo_exp))
            frac = (lv - lo_exp) / (hi_exp - lo_exp)
            return top + plot_h - frac * plot_h

        ticks = [10 ** e for e in range(lo_exp, hi_exp + 1)]
        tick_labels = [f"10^{e}" if e >= 4 or e <= -2 else f"{10**e:g}" for e in range(lo_exp, hi_exp + 1)]
    else:
        max_v = y_max if y_max is not None else max(all_vals) * 1.15
        if max_v <= y_min:
            max_v = y_min + 1.0
        step_raw = (max_v - y_min) / 5.0
        mag = 10 ** math.floor(math.log10(step_raw))
        step = mag
        for mul in (1, 2, 2.5, 5, 10):
            if mul * mag >= step_raw:
                step = mul * mag
                break
        max_v = math.ceil(max_v / step) * step if y_max is None else y_max

        def y_map(v):
            frac = (v - y_min) / (max_v - y_min)
            return top + plot_h - max(0.0, min(1.0, frac)) * plot_h

        ticks = []
        t = y_min
        while t <= max_v + 1e-9:
            ticks.append(t)
            t += step
        tick_labels = [f"{t:.2f}" if step < 0.2 else (f"{t:.1f}" if step < 2 else f"{t:.0f}") for t in ticks]

    for tv, tl in zip(ticks, tick_labels):
        yy = y_map(tv)
        ctx.set_source_rgb(0.88, 0.89, 0.92)
        ctx.set_line_width(1.0)
        ctx.move_to(left, yy)
        ctx.line_to(left + plot_w, yy)
        ctx.stroke()
        draw_text(ctx, left - 10, yy + 4, tl, size=11, align="right", color=(0.3, 0.3, 0.35))

    if ref_line is not None:
        yr = y_map(ref_line)
        ctx.save()
        ctx.set_source_rgb(0.30, 0.30, 0.36)
        ctx.set_dash([6.0, 4.0])
        ctx.set_line_width(1.3)
        ctx.move_to(left, yr)
        ctx.line_to(left + plot_w, yr)
        ctx.stroke()
        ctx.restore()

    ctx.set_source_rgb(0.25, 0.25, 0.30)
    ctx.set_line_width(1.5)
    ctx.move_to(left, top)
    ctx.line_to(left, top + plot_h)
    ctx.line_to(left + plot_w, top + plot_h)
    ctx.stroke()

    draw_text(ctx, 26, top + plot_h / 2.0, ylabel, size=13, bold=True, align="center", angle=-math.pi / 2.0)

    n_cats = len(categories)
    group_w = plot_w / max(n_cats, 1)
    bar_w = min(26.0, (group_w * 0.78) / max(len(keys), 1))
    group_bars_w = bar_w * len(keys)

    for ci, cat in enumerate(categories):
        gx = left + ci * group_w + (group_w - group_bars_w) / 2.0
        if cat in ("GeoMean", "Overall") and ci > 0:
            sx = left + ci * group_w
            ctx.save()
            ctx.set_source_rgb(0.55, 0.55, 0.62)
            ctx.set_dash([5.0, 4.0])
            ctx.move_to(sx, top)
            ctx.line_to(sx, top + plot_h)
            ctx.stroke()
            ctx.restore()

        for mi, k in enumerate(keys):
            val = series_vals[k][ci]
            bx = gx + mi * bar_w
            if val is None or (log_scale and val <= 0):
                if annotate_missing:
                    draw_text(ctx, bx + bar_w / 2.0, top + plot_h - 6, "TO", size=9, bold=True, color=(0.7, 0.1, 0.1), align="center")
                continue
            by = y_map(val)
            base_y = top + plot_h
            ctx.set_source_rgb(*colors[k])
            ctx.rectangle(bx + 1, by, max(bar_w - 2, 2), max(base_y - by, 1.5))
            ctx.fill()

            if annotate_bars:
                draw_text(ctx, bx + bar_w / 2.0, by - 4, f"{val:.2f}", size=8.5, bold=True, align="center")

            if series_err and k in series_err and series_err[k][ci] is not None:
                lo, hi = series_err[k][ci]
                if lo is not None and hi is not None and (not log_scale or lo > 0):
                    ylo = y_map(lo)
                    yhi = y_map(hi)
                    cx = bx + bar_w / 2.0
                    ctx.set_source_rgb(0.15, 0.15, 0.18)
                    ctx.set_line_width(1.2)
                    ctx.move_to(cx, ylo)
                    ctx.line_to(cx, yhi)
                    ctx.move_to(cx - 3, ylo)
                    ctx.line_to(cx + 3, ylo)
                    ctx.move_to(cx - 3, yhi)
                    ctx.line_to(cx + 3, yhi)
                    ctx.stroke()

        draw_text(
            ctx,
            left + (ci + 0.5) * group_w,
            top + plot_h + 16,
            cat,
            size=10.5,
            bold=(cat in ("GeoMean", "Overall")),
            align="right" if n_cats > 8 else "center",
            angle=-0.55 if n_cats > 8 else 0.0,
        )

    surface.write_to_png(out_path)


def plot_stage_breakdown(out_path, llvm_records):
    """Compare stage time percentages/fractions for fspta-ander vs fspta-dda on all 15 benchmarks."""
    width, height = 1480, 680
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(1.0, 1.0, 1.0)
    ctx.paint()

    left, right, top, bottom = 95, 40, 88, 130
    plot_w = width - left - right
    plot_h = height - top - bottom

    draw_text(ctx, left, 32, "llvm-test-suite: Stage Time Breakdown (FSPTA-Ander vs FSPTA-DDA)", size=19, bold=True)
    draw_text(ctx, left, 54, "Left bar: FSPTA (Ander AUX); Right bar: FSPTA (DDA AUX) — share of (PAG + AUX + SVFG + Solve) time", size=12.5, color=(0.35, 0.35, 0.40))

    stages = [
        ("pag_build_time_us", "PAG Build", (0.55, 0.58, 0.65)),
        ("aux_time_us", "AUX Stage", (0.77, 0.25, 0.30)),
        ("svfg_build_time_us", "SVFG Build", (0.90, 0.52, 0.16)),
        ("solve_time_us", "SFSA Solve", (0.29, 0.49, 0.72)),
    ]
    lx = width - right - len(stages) * 130
    for idx, (_, label, col) in enumerate(stages):
        bx = lx + idx * 130
        ctx.set_source_rgb(*col)
        ctx.rectangle(bx, 22, 14, 14)
        ctx.fill()
        draw_text(ctx, bx + 20, 34, label, size=11)

    for i in range(6):
        frac = i * 0.2
        yy = top + plot_h - frac * plot_h
        ctx.set_source_rgb(0.88, 0.89, 0.92)
        ctx.set_line_width(1.0)
        ctx.move_to(left, yy)
        ctx.line_to(left + plot_w, yy)
        ctx.stroke()
        draw_text(ctx, left - 10, yy + 4, f"{int(frac*100)}%", size=11, align="right", color=(0.3, 0.3, 0.35))

    ctx.set_source_rgb(0.25, 0.25, 0.30)
    ctx.set_line_width(1.5)
    ctx.move_to(left, top)
    ctx.line_to(left, top + plot_h)
    ctx.line_to(left + plot_w, top + plot_h)
    ctx.stroke()
    draw_text(ctx, 26, top + plot_h / 2.0, "Share of Total Analysis Time (%)", size=13, bold=True, align="center", angle=-math.pi / 2.0)

    n_cats = len(llvm_records)
    group_w = plot_w / max(n_cats, 1)
    bar_w = min(24.0, (group_w * 0.72) / 2.0)
    pair_w = bar_w * 2.0

    for ci, r in enumerate(llvm_records):
        gx = left + ci * group_w + (group_w - pair_w) / 2.0
        for mi, m in enumerate(["fspta-ander", "fspta-dda"]):
            md = r["modes"].get(m, {})
            if md.get("status") != "ok":
                continue
            vals = [as_float(md.get(sk)) or 0.0 for sk, _, _ in stages]
            tot = sum(vals)
            if tot <= 0:
                continue
            bx = gx + mi * bar_w
            cur_y = top + plot_h
            for v, (_, _, col) in zip(vals, stages):
                h = (v / tot) * plot_h
                ctx.set_source_rgb(*col)
                ctx.rectangle(bx + 1, cur_y - h, max(bar_w - 2, 2), max(h, 0.5))
                ctx.fill()
                cur_y -= h
            lbl = "A" if m == "fspta-ander" else "D"
            draw_text(ctx, bx + bar_w / 2.0, top - 6, lbl, size=9, bold=True, align="center", color=(0.3, 0.3, 0.35))

        draw_text(ctx, left + (ci + 0.5) * group_w, top + plot_h + 16, r["name"], size=10.5, align="right", angle=-0.55)

    surface.write_to_png(out_path)


def generate_plots(llvm_records, ptaben_suites, ptaben_plot_map, ptaben_count_map, llvm_var_rows, ptaben_var_rows):
    os.makedirs(PLOTS_DIR, exist_ok=True)
    cats = [r["name"] for r in llvm_records] + ["GeoMean"]

    def build_series(metric_fn):
        s = {}
        for m in MODES:
            vals = [metric_fn(r, r["modes"].get(m, {})) for r in llvm_records]
            vals.append(geomean(vals))
            s[m] = vals
        return s

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_pts_size.png"),
        "llvm-test-suite: Average Points-To Set Size (Queried Load/Store/Indirect-Call Pointers)",
        "Lower is more precise; TO = timeout (>180s) on ContextDDA",
        "Avg Points-To Set Size",
        cats,
        build_series(lambda _, md: as_float(md.get("avg_queried_pts_size")) if md.get("status") == "ok" else None),
    )

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_toplvl_pts_size.png"),
        "llvm-test-suite: Average Points-To Set Size Across All Top-Level Pointers",
        "Lower is more precise; TO = timeout (>180s) on ContextDDA",
        "Avg All Top-Level Pts Size",
        cats,
        build_series(lambda _, md: as_float(md.get("avg_toplvl_pts_size")) if md.get("status") == "ok" else None),
    )

    time_series, time_err = {}, {}
    for m in MODES:
        vals, errs = [], []
        for r in llvm_records:
            md = r["modes"].get(m, {})
            if md.get("status") != "ok":
                vals.append(None)
                errs.append(None)
            else:
                tot = as_float(md.get("total_time_us"))
                vals.append(tot / 1000.0)
                tmin = as_float(md.get("total_time_us_min"))
                tmax = as_float(md.get("total_time_us_max"))
                errs.append((tmin / 1000.0, tmax / 1000.0) if (tmin and tmax) else None)
        vals.append(geomean(vals))
        errs.append(None)
        time_series[m] = vals
        time_err[m] = errs

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_analysis_time.png"),
        "llvm-test-suite: Total Pointer Analysis Time (Median, Min-Max Error Bars)",
        "Log10 scale in milliseconds across 5 trials; TO = timeout (>180s)",
        "Analysis Time (ms, log scale)",
        cats,
        time_series,
        series_err=time_err,
        log_scale=True,
    )

    plot_stage_breakdown(os.path.join(PLOTS_DIR, "llvm_test_suite_stage_breakdown.png"), llvm_records)

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_compile_overhead.png"),
        "llvm-test-suite: Pointer Analysis Time Relative to -O3 Bitcode Compile Time",
        "Log10 scale ratio (analysis_time / o3_bitcode_compile_us); TO = timeout (>180s)",
        "Relative Compile Overhead (x)",
        cats,
        build_series(
            lambda r, md: (as_float(md.get("total_time_us")) / as_float(r["meta"].get("o3_bitcode_compile_us")))
            if (md.get("status") == "ok" and (as_float(r["meta"].get("o3_bitcode_compile_us")) or 0) > 0)
            else None
        ),
        log_scale=True,
        ref_line=1.0,
    )

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_peak_rss.png"),
        "llvm-test-suite: Peak Memory Consumption (VmHWM / Peak RSS)",
        "Lower is better; TO = timeout (>180s)",
        "Peak RSS (MB)",
        cats,
        build_series(lambda _, md: as_float(md.get("peak_rss_mb")) if md.get("status") == "ok" else None),
    )

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_singleton_stores.png"),
        "llvm-test-suite: Fraction of Stores with Singleton Points-To Set",
        "Higher indicates more stores eligible for singleton targeting / potential strong updates",
        "Singleton Store Fraction",
        cats,
        build_series(
            lambda _, md: (as_float(md.get("num_singleton_stores")) / as_float(md.get("num_stores")))
            if (md.get("status") == "ok" and (as_float(md.get("num_stores")) or 0) > 0)
            else None
        ),
        y_min=0.0,
        y_max=1.0,
    )

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_no_alias.png"),
        "llvm-test-suite: Intraprocedural NoAlias Query Fraction",
        "Higher is more precise (larger fraction of pointer pairs proven NoAlias)",
        "NoAlias Fraction",
        cats,
        build_series(lambda _, md: as_float(md.get("no_alias_fraction")) if md.get("status") == "ok" else None),
        y_min=0.0,
        y_max=1.0,
    )

    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "llvm_test_suite_correctness.png"),
        "llvm-test-suite: Runtime Pointer-Target Containment on Program Allocations",
        "Percentage of observed dynamic (deref, alloc) pairs contained in static points-to sets (100% = sound on observed input)",
        "Contained Pairs (%)",
        cats,
        build_series(
            lambda _, md: (100.0 * as_float(md.get("program_alloc_contained")) / as_float(md.get("program_alloc_pairs")))
            if (md.get("status") == "ok" and (as_float(md.get("program_alloc_pairs")) or 0) > 0)
            else None
        ),
        y_min=0.0,
        y_max=105.0,
        ref_line=100.0,
    )

    suites = list(ptaben_suites) + ["Overall"]
    pt_keys = ["avg_queried_pts_size", "avg_toplvl_pts_size", "no_alias_fraction", "num_strong_update_stores", "total_time_us", "aux_time_us", "solve_time_us", "peak_rss_mb"]
    pt_labels = {
        "avg_queried_pts_size": "Queried Pts",
        "avg_toplvl_pts_size": "TopLvl Pts",
        "no_alias_fraction": "NoAlias",
        "num_strong_update_stores": "SU Stores",
        "total_time_us": "Total Time",
        "aux_time_us": "AUX Time",
        "solve_time_us": "Solve Time",
        "peak_rss_mb": "Peak RSS",
    }
    pt_colors = {
        "avg_queried_pts_size": (0.77, 0.25, 0.30),
        "avg_toplvl_pts_size": (0.60, 0.20, 0.45),
        "no_alias_fraction": (0.29, 0.49, 0.72),
        "num_strong_update_stores": (0.20, 0.62, 0.66),
        "total_time_us": (0.90, 0.52, 0.16),
        "aux_time_us": (0.82, 0.35, 0.15),
        "solve_time_us": (0.55, 0.45, 0.75),
        "peak_rss_mb": (0.33, 0.66, 0.41),
    }
    pt_series = {
        mk: [ptaben_plot_map[s]["fspta-dda_over_fspta-ander"][mk]["geomean"] for s in suites]
        for mk in pt_keys
    }
    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "ptaben_ratios.png"),
        "PTABen: Per-Suite Geometric-Mean Ratios (FSPTA-DDA / FSPTA-Ander)",
        "All metrics across 6 PTABen suites (n=261 valid cases); dashed line at 1.0x parity",
        "Geometric Mean Ratio",
        suites,
        pt_series,
        series_keys=pt_keys,
        series_labels=pt_labels,
        series_colors=pt_colors,
        ref_line=1.0,
        annotate_missing=False,
        annotate_bars=True,
        width=1520,
    )

    cmps = ["fspta-dda_over_fspta-ander", "fspta-dda_over_ander", "fspta-dda_over_cxt", "fspta-ander_over_ander", "cxt_over_ander"]
    cmp_labels = {
        "fspta-dda_over_fspta-ander": "DDA-FS / Ander-FS",
        "fspta-dda_over_ander": "DDA-FS / Ander",
        "fspta-dda_over_cxt": "DDA-FS / CxtDDA",
        "fspta-ander_over_ander": "Ander-FS / Ander",
        "cxt_over_ander": "CxtDDA / Ander",
    }
    cmp_colors = {
        "fspta-dda_over_fspta-ander": (0.77, 0.25, 0.30),
        "fspta-dda_over_ander": (0.29, 0.49, 0.72),
        "fspta-dda_over_cxt": (0.90, 0.52, 0.16),
        "fspta-ander_over_ander": (0.33, 0.66, 0.41),
        "cxt_over_ander": (0.55, 0.45, 0.75),
    }
    metric_cats = ["total_time_us", "aux_time_us", "solve_time_us", "peak_rss_mb", "avg_queried_pts_size", "avg_load_store_pts_size", "avg_toplvl_pts_size", "no_alias_fraction", "num_strong_update_stores"]
    all_cmp_series = {
        ck: [ptaben_plot_map["Overall"][ck][mk]["geomean"] for mk in metric_cats]
        for ck in cmps
    }
    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "ptaben_all_baselines_ratios.png"),
        "PTABen Overall: Geometric-Mean Ratios Across All Baseline Comparisons",
        "Comparison across all 9 metrics (dashed line = 1.0x parity)",
        "Geometric Mean Ratio",
        metric_cats,
        all_cmp_series,
        series_keys=cmps,
        series_labels=cmp_labels,
        series_colors=cmp_colors,
        ref_line=1.0,
        annotate_missing=False,
        width=1520,
    )

    cnt_keys = ["pts_vs_fspta_ander", "noalias_vs_fspta_ander", "pts_vs_ander", "noalias_vs_ander"]
    cnt_labels = {
        "pts_vs_fspta_ander": "Smaller Pts vs FSPTA-Ander",
        "noalias_vs_fspta_ander": "Higher NoAlias vs FSPTA-Ander",
        "pts_vs_ander": "Smaller Pts vs Ander",
        "noalias_vs_ander": "Higher NoAlias vs Ander",
    }
    cnt_colors = {
        "pts_vs_fspta_ander": (0.77, 0.25, 0.30),
        "noalias_vs_fspta_ander": (0.29, 0.49, 0.72),
        "pts_vs_ander": (0.90, 0.52, 0.16),
        "noalias_vs_ander": (0.33, 0.66, 0.41),
    }
    cnt_series = {k: [] for k in cnt_keys}
    for s in ptaben_suites:
        c_fa = ptaben_count_map[s]["fspta-dda_over_fspta-ander"]
        c_an = ptaben_count_map[s]["fspta-dda_over_ander"]
        tot_valid = max(c_fa["total_cases"] - c_fa["errors_num"], 1)
        cnt_series["pts_vs_fspta_ander"].append(100.0 * c_fa["avg_queried_pts_smaller"] / tot_valid)
        cnt_series["noalias_vs_fspta_ander"].append(100.0 * c_fa["no_alias_higher"] / tot_valid)
        cnt_series["pts_vs_ander"].append(100.0 * c_an["avg_queried_pts_smaller"] / tot_valid)
        cnt_series["noalias_vs_ander"].append(100.0 * c_an["no_alias_higher"] / tot_valid)

    var_cats = ["llvm-test-suite (Median CV%)", "llvm-test-suite (Max CV%)", "PTABen (Median CV%)", "PTABen (P90 CV%)"]
    lmap = {r["mode"]: r for r in llvm_var_rows}
    pmap = {r["mode"]: r for r in ptaben_var_rows}
    var_series = {
        m: [
            as_float(lmap[m]["total_time_cv_pct_median"]),
            as_float(lmap[m]["total_time_cv_pct_max"]),
            as_float(pmap[m]["total_time_cv_pct_median"]),
            as_float(pmap[m]["total_time_cv_pct_p90"]),
        ]
        for m in MODES
    }
    plot_grouped_bars(
        os.path.join(PLOTS_DIR, "measurement_variability.png"),
        "Measurement Variability: Total Analysis Time Coefficient of Variation (CV%)",
        "Across 5 trials (llvm-test-suite) and 3 trials (PTABen); lower CV% indicates lower timing jitter",
        "Coefficient of Variation (%)",
        var_cats,
        var_series,
        annotate_missing=False,
        annotate_bars=True,
        width=1240,
    )


def main():
    llvm_path = os.path.join(RESULTS_DIR, "llvm_test_suite_results.csv")
    ptaben_path = os.path.join(RESULTS_DIR, "ptaben_results.csv")

    llvm_records = group_records(read_csv_rows(llvm_path)) if os.path.exists(llvm_path) else []
    ptaben_records = group_records(read_csv_rows(ptaben_path)) if os.path.exists(ptaben_path) else []

    llvm_var_rows = []
    if llvm_records:
        ratio_rows, per_bench_rows, overhead_rows, llvm_var_rows = summarize_llvm_suite(llvm_records)
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_llvm_ratios.csv"),
            ["comparison", "metric", "n", "geomean", "median", "min", "max"],
            ratio_rows,
        )
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_llvm_per_bench_ratios.csv"),
            ["comparison", "benchmark", "metric", "ratio"],
            per_bench_rows,
        )
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_llvm_compile_overhead.csv"),
            ["mode", "baseline", "n", "geomean", "median", "min", "max"],
            overhead_rows,
        )
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_llvm_variability.csv"),
            ["mode", "n_benchmarks", "total_time_cv_pct_median", "total_time_cv_pct_max", "aux_time_cv_pct_median", "solve_time_cv_pct_median", "peak_rss_span_mb_max"],
            llvm_var_rows,
        )

    ptaben_suites, ptaben_plot_map, ptaben_count_map, ptaben_var_rows = [], {}, {}, []
    if ptaben_records:
        p_ratio_rows, p_count_rows, ptaben_var_rows, ptaben_suites, ptaben_plot_map, ptaben_count_map = summarize_ptaben(ptaben_records)
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_ptaben_ratios.csv"),
            ["scope", "comparison", "metric", "n", "geomean", "median", "min", "max"],
            p_ratio_rows,
        )
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_ptaben_counts.csv"),
            ["scope", "comparison", "total_cases", "errors_num", "errors_den", "avg_queried_pts_smaller", "avg_queried_pts_equal", "avg_queried_pts_larger", "no_alias_higher", "no_alias_equal", "no_alias_lower"],
            p_count_rows,
        )
        write_csv_rows(
            os.path.join(RESULTS_DIR, "analysis_ptaben_variability.csv"),
            ["mode", "n_cases", "total_time_cv_pct_median", "total_time_cv_pct_p90", "total_time_cv_pct_max"],
            ptaben_var_rows,
        )

    if llvm_records and ptaben_records:
        generate_plots(llvm_records, ptaben_suites, ptaben_plot_map, ptaben_count_map, llvm_var_rows, ptaben_var_rows)
        print(f"Saved CSV analysis summaries and 13 plots -> {RESULTS_DIR}")


if __name__ == "__main__":
    main()
