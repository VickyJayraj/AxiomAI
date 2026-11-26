import Link from "next/link";
import { Layers3 } from "lucide-react";

export function Brand() {
  return <Link href="/" className="brand" aria-label="Axiom AI home">
    <span className="brand-glyph"><Layers3 size={19} strokeWidth={1.8} /></span>
    <span>Axiom<span className="brand-ai"> AI</span></span>
  </Link>;
}
