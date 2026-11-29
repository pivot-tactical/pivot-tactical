// A thin fixed banner shown when the live connection to the server drops —
// during a restart (e.g. applying an update) or any network blip. It clears
// itself when the socket reconnects, so the operator always knows whether the
// page is live.
//
// The banner is fixed to the top of the viewport, so while it is showing it
// publishes its height as `--conn-banner-h` on the root element; the body is
// padded by that amount (styles.css) so the page header sits below the banner
// instead of underneath it. The height is measured rather than assumed because
// the message wraps onto two or three lines on narrow phones.

import { useLayoutEffect, useRef } from "react";

export type ConnState = "online" | "offline" | "restarting" | "connecting";

const HEIGHT_VAR = "--conn-banner-h";

export function ConnectionBanner({ state }: { state: ConnState }) {
  const ref = useRef<HTMLDivElement>(null);
  const visible = state !== "online";

  useLayoutEffect(() => {
    const el = ref.current;
    if (!visible || !el) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty(HEIGHT_VAR, `${el.offsetHeight}px`);
    publish();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(publish) : null;
    ro?.observe(el);
    return () => {
      ro?.disconnect();
      root.style.removeProperty(HEIGHT_VAR);
    };
  }, [visible]);

  if (!visible) return null;
  const restarting = state === "restarting";
  return (
    <div
      ref={ref}
      role="status"
      style={{
        position: "fixed",
        top: 0,
        left: 0,
        right: 0,
        zIndex: 1000,
        textAlign: "center",
        padding: "6px 12px",
        fontSize: "0.9em",
        color: "#000",
        background: restarting ? "#f0c000" : "#e08020",
      }}
    >
      {restarting
        ? "PIVOT is restarting — reconnecting, the page will refresh automatically…"
        : state === "connecting"
        ? "Connecting to PIVOT — waiting for radio state…"
        : "Connection to the server lost — reconnecting…"}
    </div>
  );
}
