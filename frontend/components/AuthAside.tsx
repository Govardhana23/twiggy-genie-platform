import { IconCheck, IconShield } from "./Icons";
import { LogoMark } from "./Logo";

const POINTS = [
  "Diet, allergen and city rules enforced by the backend on every order",
  "Database prices only — no invented dishes, no made-up totals",
  "Explicit preview + single-use confirmation before anything is placed",
  "A second explicit yes required above ₹2,000 or over your budget",
];

export function AuthAside({ title, lede }: { title: string; lede: string }) {
  return (
    <aside className="auth-aside">
      <div className="auth-aside-glow" aria-hidden="true" />
      <div className="auth-aside-brand">
        <LogoMark size={44} />
        <span>Twiggy Genie</span>
      </div>
      <div className="auth-aside-copy">
        <span className="eyebrow">Food, granted wisely</span>
        <h2>{title}</h2>
        <p>{lede}</p>
      </div>
      <ul className="auth-points">
        {POINTS.map((point) => (
          <li key={point}>
            <span className="auth-point-icon"><IconCheck size={14} /></span>
            {point}
          </li>
        ))}
      </ul>
      <div className="auth-aside-foot">
        <IconShield size={16} /> 120 real restaurants · 3,000 dishes · 6 cities
      </div>
    </aside>
  );
}
