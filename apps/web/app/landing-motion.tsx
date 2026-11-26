"use client";

import { useEffect, useRef, type ReactNode } from "react";

export function LandingMotion({ children }: { children: ReactNode }) {
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const page = container.current;
    const hero = page?.querySelector<HTMLElement>(".hero");
    if (!page || !hero) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    let lastOffset = -1;
    let observer: IntersectionObserver | undefined;

    const paint = () => {
      frame = 0;
      const offset = Math.max(0, Math.min(-hero.getBoundingClientRect().top, hero.offsetHeight));
      if (offset === lastOffset) return;
      lastOffset = offset;
      hero.style.setProperty("--scene-shift", `${offset * .34}px`);
      hero.style.setProperty("--glass-shift", `${offset * -.14}px`);
      hero.style.setProperty("--glow-shift", `${offset * .17}px`);
    };
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(paint);
    };
    const stop = () => {
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      if (frame) window.cancelAnimationFrame(frame);
      frame = 0;
      lastOffset = -1;
      observer?.disconnect();
      page.removeAttribute("data-motion");
      for (const name of ["--scene-shift", "--glass-shift", "--glow-shift"]) hero.style.removeProperty(name);
    };
    const configure = () => {
      stop();
      if (reduced.matches) return;
      window.addEventListener("scroll", schedule, { passive: true });
      window.addEventListener("resize", schedule);
      paint();
      if (!("IntersectionObserver" in window)) return;
      observer = new IntersectionObserver((entries, activeObserver) => {
        for (const entry of entries) if (entry.isIntersecting) {
          entry.target.setAttribute("data-visible", "");
          activeObserver.unobserve(entry.target);
        }
      }, { threshold: .15 });
      for (const element of page.querySelectorAll("[data-reveal]")) {
        if (element.getBoundingClientRect().top < window.innerHeight) element.setAttribute("data-visible", "");
        else if (!element.hasAttribute("data-visible")) observer.observe(element);
      }
      page.dataset.motion = "on";
    };
    configure();
    reduced.addEventListener("change", configure);
    return () => {
      reduced.removeEventListener("change", configure);
      stop();
    };
  }, []);

  return <div className="landing" ref={container}>{children}</div>;
}
