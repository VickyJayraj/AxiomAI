"use client";

import { ClerkProvider, SignIn, useAuth } from "@clerk/react";
import { ArrowLeft, ArrowRight, LockKeyhole } from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useAppConfig } from "../app-config";
import { Brand } from "../brand";
import { axiomClerkLocalization } from "../clerk-localization";

function Login() {
  const { isLoaded, isSignedIn } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (isLoaded && isSignedIn) router.replace("/workspace");
  }, [isLoaded, isSignedIn, router]);
  if (!isLoaded || isSignedIn) return <p role="status">Opening your Axiom session…</p>;
  return <SignIn routing="hash" forceRedirectUrl="/workspace" signUpForceRedirectUrl="/workspace" />;
}

export default function SignInPage() {
  const config = useAppConfig();
  return <main className="auth-page">
    <Image src="/canyon.webp" alt="" fill priority sizes="100vw" className="auth-image" />
    <header><Brand /><Link href="/" className="auth-back"><ArrowLeft size={16}/> Back to Axiom</Link></header>
    <div className="auth-layout">
      <section className="auth-intro">
        <span className="eyebrow"><LockKeyhole size={14}/> YOUR AXIOM WORKSPACE</span>
        <h1>Pick up where<br/>you <em>left off.</em></h1>
        <p>Sign in to open your datasets, saved analyses, and dashboards.</p>
      </section>
      <div className="auth-panel">
        {config === undefined && <p role="status">Loading sign-in…</p>}
        {config !== undefined && (config?.clerk_publishable_key
          ? <ClerkProvider publishableKey={config.clerk_publishable_key} localization={axiomClerkLocalization}><Login /></ClerkProvider>
          : <section className="auth-unavailable">
            <h2>Sign in</h2>
            {config?.demo_auth
              ? <Link className="button button-outline" href="/workspace">Open local workspace <ArrowRight size={16}/></Link>
              : <p>Sign-in is unavailable. Try again shortly.</p>}
          </section>)}
      </div>
    </div>
  </main>;
}
