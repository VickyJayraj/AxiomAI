"use client";

import { ClerkProvider, SignIn, useAuth } from "@clerk/react";
import { ArrowLeft, ArrowRight, LockKeyhole } from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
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
  const key = process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY;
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
        {key
          ? <ClerkProvider publishableKey={key} localization={axiomClerkLocalization}><Login /></ClerkProvider>
          : <section className="auth-unavailable">
            <h2>Sign in</h2>
            <p>Clerk sign-in needs a publishable key in this environment.</p>
            <Link className="button button-outline" href="/workspace">Open local workspace <ArrowRight size={16}/></Link>
          </section>}
      </div>
    </div>
  </main>;
}
