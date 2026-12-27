"use client";

import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";

import {
  IconAlert,
  IconCheck,
  IconLock,
  IconMapPin,
  IconRefresh,
  IconShield,
  IconSparkle,
  IconUser,
} from "@/components/Icons";
import { RequireAuth } from "@/components/RequireAuth";
import { useApp } from "@/components/Providers";
import { ApiError, api, errorMessage } from "@/lib/api";
import { allergenLabel, dateTime, dietLabel, rupees } from "@/lib/format";
import type { User } from "@/lib/types";

const FALLBACK_CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const FALLBACK_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

const DIET_OPTIONS = [
  { value: "veg", label: "Vegetarian", hint: "No meat, fish or egg." },
  { value: "nonveg", label: "Non-vegetarian", hint: "Everything the catalog allows." },
  { value: "eggetarian", label: "Eggetarian", hint: "Vegetarian plus egg dishes." },
  { value: "jain", label: "Jain", hint: "Jain-friendly dishes only." },
];

export default function ProfilePage() {
  return (
    <RequireAuth>
      <ProfileView />
    </RequireAuth>
  );
}

function ProfileView() {
  const { user, meta, updateUserLocal, refreshUser, refreshCart, toast, signOut } = useApp();
  const cities = meta?.catalog?.cities?.length ? meta.catalog.cities : FALLBACK_CITIES;
  const allergenOptions = meta?.catalog?.allergens?.length ? meta.catalog.allergens : FALLBACK_ALLERGENS;

  const [name, setName] = useState("");
  const [diet, setDiet] = useState("nonveg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [city, setCity] = useState("Bengaluru");
  const [address, setAddress] = useState("");
  const [budget, setBudget] = useState("");
  const [customAllergen, setCustomAllergen] = useState("");
  const [hydratedFor, setHydratedFor] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Hydrate the form from the signed-in profile once per user.
  useEffect(() => {
    if (!user || hydratedFor === user.id) return;
    setName(user.name || "");
    setDiet(user.diet || "nonveg");
    setAllergens(user.allergens || []);
    setCity(user.city || "Bengaluru");
    setAddress(user.address || "");
    setBudget(user.budget ? String(user.budget) : "");
    setHydratedFor(user.id);
  }, [user, hydratedFor]);

  const extraAllergens = useMemo(
    () => allergens.filter((token) => !allergenOptions.includes(token)),
    [allergenOptions, allergens],
  );

  function toggleAllergen(token: string) {
    setAllergens((prev) => (prev.includes(token) ? prev.filter((t) => t !== token) : [...prev, token]));
  }

  function addCustomAllergen() {
    const raw = customAllergen.trim().toLowerCase().replace(/\s+/g, "_");
    if (!raw) return;
    if (!allergens.includes(raw)) setAllergens((prev) => [...prev, raw]);
    setCustomAllergen("");
  }

  const dirty = useMemo(() => {
    if (!user) return false;
    const originalBudget = user.budget ? String(user.budget) : "";
    const sameAllergens =
      [...allergens].sort().join("|") === [...(user.allergens || [])].sort().join("|");
    return (
      name.trim() !== (user.name || "") ||
      diet !== user.diet ||
      city !== user.city ||
      address.trim() !== (user.address || "") ||
      budget.trim() !== originalBudget ||
      !sameAllergens
    );
  }, [user, name, diet, city, address, budget, allergens]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (saving || !user) return;
    setError(null);
    const trimmedAddress = address.trim();
    const generatedDefault = `City centre, ${city}`;
    const wasDefault = user.address === `City centre, ${user.city}`;
    const isDefaultForNewCity = trimmedAddress === generatedDefault || trimmedAddress === "";
    const payload: Record<string, unknown> = {
      diet,
      allergens,
      city,
      // Null clears the optional budget; a blank name becomes "Guest".
      budget: budget.trim() ? Math.round(Number(budget)) : null,
      name: name.trim(),
    };
    if (!(wasDefault && isDefaultForNewCity)) {
      // Omit the address when it is still the generated default so it keeps
      // following city changes on the server.
      payload.address = trimmedAddress || generatedDefault;
    }
    setSaving(true);
    try {
      const res = await api.updateProfile(payload);
      const nextUser = (res.user || res) as User;
      updateUserLocal(nextUser);
      setHydratedFor(nextUser.id);
      await refreshCart();
      toast("Profile saved. Active confirmations based on the old profile were invalidated.", "success");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        void signOut();
        return;
      }
      const message = errorMessage(err);
      setError(message);
      toast(message, "error");
    } finally {
      setSaving(false);
    }
  }

  async function resetForm() {
    const fresh = await refreshUser();
    if (fresh) setHydratedFor(null);
  }

  if (!user) return null;

  const policies = meta?.policies;
  const usesDefaultAddress = user.address === `City centre, ${user.city}`;

  return (
    <div className="page profile-page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Your guardrails</span>
          <h1>Safety profile</h1>
          <p>
            These rules are checked by the backend on every search, add-to-cart, preview and order — across chat, REST and
            MCP. Editing them invalidates any confirmation that was issued under the old rules.
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => void resetForm()} disabled={saving}>
          <IconRefresh size={16} /> Reload profile
        </button>
      </header>

      <div className="profile-layout">
        <form className="profile-form-card" onSubmit={onSubmit} noValidate>
          <div className="card-head-row">
            <div>
              <span className="eyebrow">Account</span>
              <h2>Who&apos;s ordering</h2>
            </div>
            <span className="pill pill-muted">
              <IconUser size={12} /> {user.is_eval ? "Guest profile" : "Member"}
            </span>
          </div>

          <div className="profile-account-row">
            <div>
              <span className="muted tiny">Signed in as</span>
              <strong className="profile-email">{user.email}</strong>
            </div>
            <div>
              <span className="muted tiny">Member since</span>
              <strong>{dateTime(user.created_at)}</strong>
            </div>
          </div>

          <div className="form-grid-2">
            <label className="field">
              <span className="field-label">Display name</span>
              <input
                type="text"
                className="input"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="What should Genie call you?"
                maxLength={120}
                autoComplete="name"
              />
            </label>
            <label className="field">
              <span className="field-label">Delivery city</span>
              <select
                className="input select"
                value={city}
                onChange={(e) => {
                  const nextCity = e.target.value;
                  // Keep the generated default visibly following the city.
                  if (!address.trim() || address.trim() === `City centre, ${city}` || address.trim() === `City centre, ${user.city}`) {
                    setAddress(`City centre, ${nextCity}`);
                  }
                  setCity(nextCity);
                }}
              >
                {cities.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
              <span className="field-hint">Genie only searches and orders from restaurants in this city.</span>
            </label>
          </div>

          <fieldset className="field fieldset">
            <legend className="field-label">Diet</legend>
            <div className="diet-grid">
              {DIET_OPTIONS.map((opt) => (
                <label key={opt.value} className={`diet-option${diet === opt.value ? " selected" : ""}`}>
                  <input type="radio" name="diet" value={opt.value} checked={diet === opt.value} onChange={() => setDiet(opt.value)} />
                  <span className="diet-option-body">
                    <strong>{opt.label}</strong>
                    <span>{opt.hint}</span>
                  </span>
                  <span className="diet-check">{diet === opt.value ? <IconCheck size={13} /> : null}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset className="field fieldset">
            <legend className="field-label">Allergens to avoid</legend>
            <div className="chip-toggle-row">
              {allergenOptions.map((a) => {
                const active = allergens.includes(a);
                return (
                  <button
                    key={a}
                    type="button"
                    className={`chip-toggle${active ? " active" : ""}`}
                    onClick={() => toggleAllergen(a)}
                    aria-pressed={active}
                  >
                    {active ? <IconCheck size={13} /> : null} {allergenLabel(a)}
                  </button>
                );
              })}
            </div>
            {extraAllergens.length > 0 ? (
              <div className="chip-toggle-row chip-toggle-extra">
                {extraAllergens.map((a) => (
                  <button
                    key={a}
                    type="button"
                    className="chip-toggle active"
                    onClick={() => setAllergens((prev) => prev.filter((t) => t !== a))}
                    title="Remove custom allergen"
                  >
                    {allergenLabel(a)} <span aria-hidden="true">×</span>
                  </button>
                ))}
              </div>
            ) : null}
            <div className="inline-add">
              <input
                type="text"
                className="input input-sm"
                value={customAllergen}
                onChange={(e) => setCustomAllergen(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addCustomAllergen();
                  }
                }}
                placeholder="Add another allergen, e.g. mustard"
                aria-label="Add a custom allergen"
                maxLength={48}
              />
              <button type="button" className="btn btn-secondary btn-sm" onClick={addCustomAllergen} disabled={!customAllergen.trim()}>
                Add
              </button>
            </div>
            <span className="field-hint">
              Dishes containing any listed allergen are blocked server-side. Custom allergens are matched against every
              allergen token on a dish.
            </span>
          </fieldset>

          <div className="form-grid-2">
            <label className="field">
              <span className="field-label">Per-order budget (₹)</span>
              <input
                type="number"
                className="input"
                min={1}
                step={1}
                inputMode="numeric"
                value={budget}
                onChange={(e) => setBudget(e.target.value)}
                placeholder="No limit"
              />
              <span className="field-hint">Orders above it need a second explicit yes. Leave blank for no budget cap.</span>
            </label>
            <label className="field">
              <span className="field-label">Delivery address</span>
              <input
                type="text"
                className="input"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder={`City centre, ${city}`}
                maxLength={500}
              />
              <span className="field-hint">
                {usesDefaultAddress
                  ? "You're using the generated default, which follows your city automatically."
                  : "Orders are delivered to this profile-locked address."}
              </span>
            </label>
          </div>

          {error ? (
            <div className="notice notice-error" role="alert">
              <IconAlert size={16} /> {error}
            </div>
          ) : null}

          <div className="profile-save-row">
            <button type="submit" className="btn btn-primary btn-lg" disabled={saving || !dirty}>
              {saving ? "Saving…" : dirty ? "Save profile" : "Saved"}
            </button>
            {dirty ? (
              <button type="button" className="btn btn-ghost" onClick={() => setHydratedFor(null)} disabled={saving}>
                Discard changes
              </button>
            ) : null}
            <span className="muted tiny">Changes apply immediately to chat, REST and MCP calls.</span>
          </div>
        </form>

        <aside className="profile-side">
          <section className="detail-card profile-snapshot">
            <span className="eyebrow">Current snapshot</span>
            <h3>What Genie will enforce</h3>
            <ul className="snapshot-list">
              <li>
                <span className="snapshot-label">Diet</span>
                <strong>{dietLabel(user.diet)}</strong>
              </li>
              <li>
                <span className="snapshot-label">Delivery city</span>
                <strong>{user.city}</strong>
              </li>
              <li>
                <span className="snapshot-label">Allergens</span>
                <strong>{(user.allergens || []).length ? (user.allergens || []).map(allergenLabel).join(", ") : "None listed"}</strong>
              </li>
              <li>
                <span className="snapshot-label">Budget</span>
                <strong>{user.budget ? rupees(user.budget) : "No cap"}</strong>
              </li>
              <li>
                <span className="snapshot-label">Address</span>
                <strong>
                  <IconMapPin size={13} /> {user.address}
                </strong>
              </li>
            </ul>
          </section>

          <section className="detail-card profile-policies">
            <span className="eyebrow">Backend policies</span>
            <h3>Fixed guardrails</h3>
            <ul className="policy-list">
              <li>
                <IconLock size={15} />
                <div>
                  <strong>Single-use confirmation</strong>
                  <span>Previews expire after {policies?.confirmation_ttl_seconds ?? 300}s and work once.</span>
                </div>
              </li>
              <li>
                <IconShield size={15} />
                <div>
                  <strong>High-value second yes</strong>
                  <span>Orders above {rupees(policies?.high_value_threshold_inr ?? 2000)} or above budget need an extra confirmation.</span>
                </div>
              </li>
              <li>
                <IconSparkle size={15} />
                <div>
                  <strong>Catalog prices only</strong>
                  <span>Delivery fee and tax are always ₹0; totals are computed from database prices.</span>
                </div>
              </li>
            </ul>
            <span className="muted tiny">
              Limits: {policies?.max_line_quantity ?? 20} per line · {policies?.max_cart_quantity ?? 99} per cart.
            </span>
          </section>
        </aside>
      </div>
    </div>
  );
}
