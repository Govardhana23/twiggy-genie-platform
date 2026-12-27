"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";

import { AuthAside } from "@/components/AuthAside";
import { IconArrowRight, IconCheck } from "@/components/Icons";
import { useApp } from "@/components/Providers";
import { api, errorMessage } from "@/lib/api";
import { allergenLabel } from "@/lib/format";

const FALLBACK_CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const FALLBACK_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

const DIET_OPTIONS = [
  { value: "veg", label: "Vegetarian", hint: "No meat, fish or egg." },
  { value: "nonveg", label: "Non-vegetarian", hint: "Everything on the menu." },
  { value: "eggetarian", label: "Eggetarian", hint: "Vegetarian plus egg dishes." },
  { value: "jain", label: "Jain", hint: "Vegetarian, Jain-friendly dishes only." },
];

export default function SignupPage() {
  const router = useRouter();
  const { user, authReady, meta, setSession, toast } = useApp();

  const cities = meta?.catalog?.cities?.length ? meta.catalog.cities : FALLBACK_CITIES;
  const allergenOptions = meta?.catalog?.allergens?.length ? meta.catalog.allergens : FALLBACK_ALLERGENS;

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [customAllergen, setCustomAllergen] = useState("");
  const [budget, setBudget] = useState("");
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (authReady && user) router.replace("/chat");
  }, [authReady, user, router]);

  // Keep the chosen city valid if the catalog arrives after first render.
  useEffect(() => {
    if (cities.length && !cities.includes(city)) setCity(cities[0]);
  }, [cities, city]);

  const extraAllergens = useMemo(
    () => allergens.filter((token) => !allergenOptions.includes(token)),
    [allergenOptions, allergens],
  );

  function toggleAllergen(token: string) {
    setAllergens((prev) => (prev.includes(token) ? prev.filter((t) => t !== token) : [...prev, token]));
  }

  function addCustomAllergen() {
    const raw = customAllergen.trim().toLowerCase();
    if (!raw) return;
    if (!allergens.includes(raw)) setAllergens((prev) => [...prev, raw]);
    setCustomAllergen("");
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(null);
    if (!email.trim() || !/^\S+@\S+\.\S+$/.test(email.trim())) {
      setError("Enter a valid email address.");
      return;
    }
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    const payload: Record<string, unknown> = {
      email: email.trim(),
      password,
      city,
      diet,
      allergens,
    };
    if (name.trim()) payload.name = name.trim();
    if (budget.trim() && Number(budget) > 0) payload.budget = Math.round(Number(budget));
    if (address.trim()) payload.address = address.trim();

    setBusy(true);
    try {
      const res = await api.signup(payload);
      await setSession(res.token, res.user);
      toast("Profile created — welcome to Twiggy Genie!", "success");
      router.push("/chat");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-shell auth-shell-wide">
        <AuthAside
          title="One profile. Every order checked against it."
          lede="Your diet, allergies, delivery city and budget live on your profile — and the backend enforces them on chat, REST and MCP alike."
        />
        <section className="auth-card auth-card-wide">
          <div className="auth-card-head">
            <span className="eyebrow">Create your profile</span>
            <h1>Set up your safety profile</h1>
            <p>Genie uses these rules to filter every search and validate every cart server-side.</p>
          </div>
          <form onSubmit={onSubmit} className="form" noValidate>
            <div className="form-grid-2">
              <label className="field">
                <span className="field-label">Name <em>optional</em></span>
                <input
                  type="text"
                  name="name"
                  autoComplete="name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="What should Genie call you?"
                  className="input"
                  maxLength={120}
                />
              </label>
              <label className="field">
                <span className="field-label">Delivery city</span>
                <select className="input select" value={city} onChange={(e) => setCity(e.target.value)} name="city">
                  {cities.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="form-grid-2">
              <label className="field">
                <span className="field-label">Email</span>
                <input
                  type="email"
                  name="email"
                  autoComplete="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                  className="input"
                />
              </label>
              <label className="field">
                <span className="field-label">Password <em>min 8 characters</em></span>
                <input
                  type="password"
                  name="password"
                  autoComplete="new-password"
                  required
                  minLength={8}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Choose a password"
                  className="input"
                />
              </label>
            </div>

            <fieldset className="field fieldset">
              <legend className="field-label">Diet</legend>
              <div className="diet-grid">
                {DIET_OPTIONS.map((opt) => (
                  <label key={opt.value} className={`diet-option${diet === opt.value ? " selected" : ""}`}>
                    <input
                      type="radio"
                      name="diet"
                      value={opt.value}
                      checked={diet === opt.value}
                      onChange={() => setDiet(opt.value)}
                    />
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
              <legend className="field-label">Allergens to avoid <em>optional</em></legend>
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
                    <button key={a} type="button" className="chip-toggle active" onClick={() => setAllergens((prev) => prev.filter((t) => t !== a))}>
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
                  placeholder="Other allergen, e.g. sesame seeds"
                  aria-label="Add a custom allergen"
                />
                <button type="button" className="btn btn-secondary btn-sm" onClick={addCustomAllergen} disabled={!customAllergen.trim()}>
                  Add
                </button>
              </div>
            </fieldset>

            <div className="form-grid-2">
              <label className="field">
                <span className="field-label">Budget per order <em>optional · ₹</em></span>
                <input
                  type="number"
                  min={1}
                  step={1}
                  inputMode="numeric"
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                  placeholder="e.g. 500"
                  className="input"
                />
                <span className="field-hint">Orders above your budget trigger an extra explicit confirmation.</span>
              </label>
              <label className="field">
                <span className="field-label">Delivery address <em>optional</em></span>
                <input
                  type="text"
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                  placeholder={`City centre, ${city}`}
                  className="input"
                  maxLength={500}
                />
                <span className="field-hint">Leave blank to use &ldquo;City centre, {city}&rdquo;, which follows your city.</span>
              </label>
            </div>

            {error ? <div className="notice notice-error" role="alert">{error}</div> : null}
            <button type="submit" className="btn btn-primary btn-block btn-lg" disabled={busy}>
              {busy ? "Creating your profile…" : "Create profile & open Genie"} {!busy && <IconArrowRight size={17} />}
            </button>
          </form>
          <p className="auth-switch">
            Already have an account? <Link href="/login">Sign in</Link>
          </p>
        </section>
      </div>
    </div>
  );
}
