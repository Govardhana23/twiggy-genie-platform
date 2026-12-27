"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useApp } from "./Providers";
import { Logo } from "./Logo";
import { IconCart, IconLogout } from "./Icons";

const LINKS = [
  { href: "/chat", label: "Chat" },
  { href: "/orders", label: "Orders" },
  { href: "/profile", label: "Profile" },
  { href: "/connect", label: "Connect MCP" },
];

export function SiteHeader() {
  const pathname = usePathname() || "/";
  const { user, cart, openCart, signOut } = useApp();
  const cartCount = cart?.item_count || 0;

  return (
    <header className="site-header">
      <div className="site-header-inner">
        <Logo />
        <nav className="main-nav" aria-label="Primary">
          {LINKS.map((link) => {
            const active = pathname === link.href || pathname.startsWith(link.href + "/");
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`nav-link${active ? " active" : ""}`}
                aria-current={active ? "page" : undefined}
              >
                {link.label}
              </Link>
            );
          })}
        </nav>
        <div className="header-actions">
          {user ? (
            <>
              <button
                type="button"
                className="cart-button"
                onClick={openCart}
                aria-label={`Open cart, ${cartCount} item${cartCount === 1 ? "" : "s"}`}
              >
                <IconCart size={18} />
                <span className="cart-button-label">Cart</span>
                {cartCount > 0 ? <span className="cart-badge">{cartCount}</span> : null}
              </button>
              <span className="user-chip" title={user.email}>
                <span className="user-avatar">{(user.name || user.email || "G").slice(0, 1).toUpperCase()}</span>
                <span className="user-chip-name">{user.name || "Genie guest"}</span>
              </span>
              <button type="button" className="icon-button" onClick={() => void signOut()} aria-label="Sign out" title="Sign out">
                <IconLogout size={18} />
              </button>
            </>
          ) : (
            <>
              <Link href="/login" className="btn btn-ghost btn-sm">
                Sign in
              </Link>
              <Link href="/signup" className="btn btn-primary btn-sm">
                Get started
              </Link>
            </>
          )}
        </div>
      </div>
    </header>
  );
}
