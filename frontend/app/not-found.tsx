import Link from "next/link";

import { IconArrowRight, IconSearch } from "@/components/Icons";

export default function NotFound() {
  return (
    <div className="not-found">
      <span className="eyebrow">404 · off the menu</span>
      <h1>
        This dish isn&apos;t in the <em>catalog.</em>
      </h1>
      <p>The page you were looking for doesn&apos;t exist. Genie only serves what&apos;s real — so here are real routes instead.</p>
      <div className="hero-cta hero-cta-center">
        <Link href="/" className="btn btn-primary btn-lg">
          <IconSearch size={17} /> Back home
        </Link>
        <Link href="/chat" className="btn btn-secondary btn-lg">
          Ask Genie <IconArrowRight size={16} />
        </Link>
      </div>
    </div>
  );
}
