import Link from "next/link";
import Image from "next/image";
import {
  ArrowDown, ArrowRight, ArrowUpRight, ChartNoAxesCombined, ChartSpline, Check, Database, ScanSearch,
} from "lucide-react";
import { Brand } from "./brand";
import { LandingMotion } from "./landing-motion";
import "./landing.css";

const steps = [
  { title: "Bring your data", text: "Upload a CSV or Excel file. See the columns, missing values, and duplicate rows before you run an analysis.", icon: Database },
  { title: "Ask a business question", text: "Compare quarters, investigate a margin drop, or group results by any supported column.", icon: ScanSearch },
  { title: "Open the evidence", text: "See the calculation behind a chart, download its rows, and pin it to your dashboard.", icon: ChartSpline },
];

const contributions = [
  { title: "Furniture product costs", amount: "−$207,000", width: "99%" },
  { title: "West discounts", amount: "−$170,775", width: "82%" },
  { title: "Refunds", amount: "−$78,825.75", width: "38%" },
];

function RetailPreview() {
  return <div className="hero-visual">
    <div className="glass-orbit orbit-back" aria-hidden="true"/>
    <div className="glass-orbit orbit-front" aria-hidden="true"/>
    <figure className="glass hero-report">
      <figcaption><span><ChartNoAxesCombined size={17} strokeWidth={1.8}/> Retail sample</span><span>Q2 2025</span></figcaption>
      <div className="hero-metrics">
        <div><span>Net revenue</span><strong>$2.84M</strong><small className="positive">+5.72%</small></div>
        <div><span>Contribution profit</span><strong>$761K</strong><small className="negative">−28.42%</small></div>
      </div>
      <div className="hero-compare">
        <span>Contribution margin</span>
        <div><span>Q1</span><i style={{ width: "89%" }}/><strong>39.53%</strong></div>
        <div><span>Q2</span><i style={{ width: "61%" }}/><strong>26.76%</strong></div>
      </div>
      <div className="hero-report-status"><Check size={14}/> Figures reconciled to the retail dataset</div>
    </figure>
  </div>;
}

export default function Home() {
  return <LandingMotion>
    <header className="landing-nav glass">
      <Brand />
      <nav aria-label="Primary">
        <a className="nav-about" href="#workflow">How it works</a>
        <Link href="/sign-in" className="button button-light button-small">Sign in <ArrowUpRight size={16} /></Link>
      </nav>
    </header>
    <main>
      <section className="hero">
        <div className="hero-scene"><Image src="/canyon.webp" alt="" fill preload sizes="100vw" className="hero-image" /></div>
        <div className="hero-shadow" />
        <div className="hero-nebula" aria-hidden="true" />
        <div className="hero-content">
          <div className="hero-intro">
            <p className="eyebrow"><span /> DATA INTELLIGENCE WORKSPACE</p>
            <h1>Follow the <em>evidence.</em></h1>
            <p className="hero-copy">Ask questions of your data and see how each answer was calculated, from the source rows to the final chart.</p>
            <div className="hero-actions">
              <Link href="/workspace?sample=1" className="button button-accent">Try the retail sample <ArrowRight size={18} /></Link>
              <Link href="/workspace" className="hero-link">Upload your data</Link>
            </div>
          </div>
          <RetailPreview />
        </div>
        <a className="hero-scroll" href="#workflow"><span><ArrowDown size={15} /></span> Explore the workflow</a>
      </section>
      <section id="workflow" className="workflow">
        <div className="workflow-head" data-reveal>
          <h2>From spreadsheet <em>to evidence.</em></h2>
          <p>Keep the data, the question, and the calculation together in one workspace.</p>
        </div>
        <div className="workflow-grid">{steps.map(({ icon: Icon, title, text }) =>
          <article className="glass workflow-card" data-reveal key={title}>
            <span className="workflow-icon"><Icon size={24} strokeWidth={1.55}/></span><h3>{title}</h3><p>{text}</p>
          </article>)}</div>
      </section>
      <section className="sample-story" aria-labelledby="sample-title">
        <div className="sample-scene" aria-hidden="true"/>
        <div className="sample-inner">
          <div data-reveal>
            <p className="eyebrow"><span/> THE RETAIL BENCHMARK</p>
            <h2 id="sample-title">Sales rose.<br/>Profit <em>fell.</em></h2>
            <p>The sample’s Q2 contribution profit fell by $302,307. Follow the analysis to see what moved it and inspect the calculation behind each result.</p>
            <Link href="/workspace?sample=1" className="button button-accent">Run the sample analysis <ArrowRight size={17}/></Link>
          </div>
          <figure className="glass contribution-card" data-reveal>
            <figcaption>Largest negative contributions <span>Q2 vs. Q1</span></figcaption>
            <ol>{contributions.map(item => <li key={item.title}>
              <div><span>{item.title}</span><strong>{item.amount}</strong></div>
              <div className="contribution-track"><span style={{ width: item.width }}/></div>
            </li>)}</ol>
            <p>Refunds were concentrated in Marketplace.</p>
          </figure>
        </div>
      </section>
    </main>
    <footer className="landing-footer"><Brand /><Link href="/sign-in">Sign in <ArrowUpRight size={15}/></Link></footer>
  </LandingMotion>;
}
