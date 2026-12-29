/** @odoo-module **/
/* ERP Heritage - Dashboard Builder
 * Live chart size. A chart drawn into a fixed viewBox (say 480 x 280) with
 * preserveAspectRatio "meet" letterboxes as soon as its widget is resized to a
 * different shape: the drawing keeps its proportions and leaves empty bands
 * beside or below it. This hook measures the box the chart actually has and
 * hands back its width and height, so a chart can lay itself out in real
 * pixels and fill the widget in both directions.
 *
 * The measured box is the chart root (.eh_board_chart) minus any in-flow
 * siblings of the <svg> (legend rows, captions). Absolutely positioned
 * overlays such as the zoom bar take no room and are not subtracted.
 *
 * The <svg> is taken out of the flow while the root is measured, so its own
 * drawn height can never feed back into the measurement. When the root's
 * height comes only from its content (the stacked phone layout, an editor
 * preview, a print layout) nothing is left once the svg is out, and the hook
 * keeps the chart's default height instead of ratcheting on its own size. */

import { useRef, useState, onMounted, onWillUnmount } from "@odoo/owl";

export function useChartSize(refName, defaults, limits = {}) {
    const ref = useRef(refName);
    const minWidth = limits.minWidth || 200;
    const minHeight = limits.minHeight || 140;
    const size = useState({ width: defaults.width, height: defaults.height, measured: false });
    let observer = null;

    // ResizeObserver already delivers once per frame, after layout, so measure
    // straight in its callback. A requestAnimationFrame hop would stall in a
    // background tab and leave the chart letterboxed until the next resize.
    const measure = () => {
        const root = ref.el;
        if (!root || !root.isConnected) return;
        const svg = [...root.children].find((child) => child.tagName.toLowerCase() === "svg");
        const width = root.clientWidth;
        // Read the box with the svg collapsed: a definite height is unchanged,
        // a content-sized one collapses to the other children. The style is
        // restored in the same task, before any paint.
        let height;
        if (svg) {
            const previous = svg.style.display;
            svg.style.display = "none";
            height = root.clientHeight;
            svg.style.display = previous;
        } else {
            height = root.clientHeight;
        }
        for (const child of root.children) {
            if (child === svg) continue;
            const style = window.getComputedStyle(child);
            if (style.position === "absolute" || style.position === "fixed"
                || style.display === "none") continue;
            height -= child.getBoundingClientRect().height
                + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0);
        }
        if (!(width > 0)) return;
        const nextWidth = Math.max(minWidth, Math.floor(width));
        // Nothing left once the svg is out means a content-sized root: keep the
        // default height. A real but small box is clamped to the minimum.
        const nextHeight = height > 4 ? Math.max(minHeight, Math.floor(height)) : defaults.height;
        // A one-pixel tolerance on growth absorbs sub-pixel rounding. A smaller
        // box is always taken, so the drawing never ends up larger than its box
        // (which would show a scrollbar and narrow the chart).
        if (nextWidth < size.width || nextWidth - size.width > 1) size.width = nextWidth;
        if (nextHeight < size.height || nextHeight - size.height > 1) size.height = nextHeight;
        size.measured = true;
    };
    onMounted(() => {
        measure();
        if (typeof ResizeObserver !== "undefined" && ref.el) {
            observer = new ResizeObserver(measure);
            observer.observe(ref.el);
        } else {
            window.addEventListener("resize", measure);
        }
    });
    onWillUnmount(() => {
        if (observer) observer.disconnect();
        else window.removeEventListener("resize", measure);
    });
    return size;
}
