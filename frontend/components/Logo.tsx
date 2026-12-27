import Link from "next/link";

export function LogoMark({ size = 34 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="tg-lamp" x1="8" y1="10" x2="42" y2="40" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#ffd27a" />
          <stop offset="0.55" stopColor="#ff8a3d" />
          <stop offset="1" stopColor="#e0483f" />
        </linearGradient>
      </defs>
      <circle cx="24" cy="24" r="22" fill="rgba(255,138,61,0.12)" stroke="rgba(255,178,102,0.35)" />
      <path
        d="M11 28.5h22.5c1.8 0 3.4 1.1 4.1 2.8l1.1 2.7H14.4c-2.3 0-4.2-1.6-4.6-3.7l-.2-1.2c-.1-.4.5-.6 1.4-.6z"
        fill="url(#tg-lamp)"
      />
      <path
        d="M16 28.5c.4-4.6 4-8 8.5-8 4.6 0 8.2 3.4 8.6 8"
        stroke="url(#tg-lamp)"
        strokeWidth="2.2"
        strokeLinecap="round"
      />
      <path d="M22 20.5l2.5-2.8 2.5 2.8" stroke="#ffd27a" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M24 35v5.5M18.5 40.5h11" stroke="url(#tg-lamp)" strokeWidth="2.2" strokeLinecap="round" />
      <path
        d="M24.5 8.5c.5 2.4 2.6 3.4 2.6 6a2.6 2.6 0 11-5.2 0c0-1.1.4-2 1.1-2.8.2.8.7 1.2 1.2 1.4.3-1.6.4-3.1.3-4.6z"
        fill="#ffd27a"
      />
      <circle cx="35.5" cy="13" r="1.3" fill="#ffd27a" />
      <circle cx="12.5" cy="15.5" r="1" fill="rgba(255,210,122,0.7)" />
    </svg>
  );
}

export function Logo() {
  return (
    <Link href="/" className="brand" aria-label="Twiggy Genie home">
      <LogoMark size={36} />
      <span className="brand-text">
        <span className="brand-name">Twiggy Genie</span>
        <span className="brand-sub">Food, granted wisely</span>
      </span>
    </Link>
  );
}
