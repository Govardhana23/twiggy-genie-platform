"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { api, errorMessage } from "@/lib/api";
import { allergenLabel, rupees, vegLabel } from "@/lib/format";
import type { CartItem } from "@/lib/types";
import { IconArrowRight, IconCart, IconClock, IconMapPin, IconMinus, IconPlus, IconRefresh, IconTrash, IconX } from "./Icons";
import { useApp } from "./Providers";

export function CartDrawer() {
  const { cartOpen, closeCart, cart, refreshCart, cartLoading, toast, user } = useApp();
  const [busyDish, setBusyDish] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    if (cartOpen) void refreshCart();
  }, [cartOpen, refreshCart]);

  useEffect(() => {
    if (!cartOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeCart();
    };
    window.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [cartOpen, closeCart]);

  const changeQty = useCallback(
    async (item: CartItem, nextQty: number) => {
      setBusyDish(item.dish_id);
      try {
        await api.addToCart({ dish_id: item.dish_id, set_quantity: Math.max(0, nextQty) });
        await refreshCart();
      } catch (err) {
        toast(errorMessage(err), "error");
        await refreshCart();
      } finally {
        setBusyDish(null);
      }
    },
    [refreshCart, toast],
  );

  const clearCart = useCallback(async () => {
    if (!cart?.items?.length) return;
    setClearing(true);
    try {
      for (const item of cart.items) {
        await api.addToCart({ dish_id: item.dish_id, set_quantity: 0 });
      }
      await refreshCart();
      toast("Cart cleared.", "success");
    } catch (err) {
      toast(errorMessage(err), "error");
      await refreshCart();
    } finally {
      setClearing(false);
    }
  }, [cart, refreshCart, toast]);

  if (!cartOpen) return null;

  const items = cart?.items || [];
  const restaurant = cart?.restaurant;
  const warnings = cart?.warnings || [];
  const isEmpty = !items.length;

  return (
    <div className="drawer-root" role="dialog" aria-modal="true" aria-label="Your cart">
      <button type="button" className="drawer-overlay" aria-label="Close cart" onClick={closeCart} />
      <aside className="cart-drawer">
        <div className="drawer-header">
          <div className="drawer-title">
            <span className="eyebrow">Your tray</span>
            <h2>Cart</h2>
          </div>
          <div className="drawer-header-actions">
            <button
              type="button"
              className="icon-button"
              onClick={() => void refreshCart()}
              aria-label="Refresh cart"
              title="Refresh cart"
              disabled={cartLoading}
            >
              <IconRefresh size={17} className={cartLoading ? "spin" : ""} />
            </button>
            <button type="button" className="icon-button" onClick={closeCart} aria-label="Close cart">
              <IconX size={18} />
            </button>
          </div>
        </div>

        <div className="drawer-body">
          {isEmpty ? (
            <div className="cart-empty">
              <span className="empty-icon">
                <IconCart size={26} />
              </span>
              <h3>Your cart is empty</h3>
              <p>Tell Genie what you&apos;re craving. It searches real restaurants in {user?.city || "your city"} that fit your diet and allergies.</p>
              <Link href="/chat" className="btn btn-primary" onClick={closeCart}>
                Ask Genie for a dish <IconArrowRight size={16} />
              </Link>
            </div>
          ) : (
            <>
              {restaurant ? (
                <div className="cart-restaurant">
                  <div>
                    <span className="eyebrow">From</span>
                    <strong>{restaurant.name}</strong>
                    <span className="muted small">
                      {restaurant.id}
                      {restaurant.cuisine ? ` · ${restaurant.cuisine}` : ""}
                      {restaurant.city ? ` · ${restaurant.city}` : ""}
                      {restaurant.is_open === false ? " · currently closed" : ""}
                    </span>
                  </div>
                  {typeof cart?.eta_minutes === "number" ? (
                    <span className="pill pill-muted">
                      <IconClock size={13} /> ~{cart.eta_minutes} min
                    </span>
                  ) : null}
                </div>
              ) : null}

              {warnings.length > 0 ? (
                <div className="notice notice-warn" role="alert">
                  {warnings.map((w, i) => (
                    <p key={i}>{w.message || w.reasons?.map((r) => r.message).join(" ") || "This cart needs attention before checkout."}</p>
                  ))}
                </div>
              ) : null}

              <ul className="cart-items">
                {items.map((item) => {
                  const blockedReasons = [...(item.blocked_reasons || []), ...(item.availability_reasons || [])];
                  const busy = busyDish === item.dish_id || clearing;
                  return (
                    <li key={item.dish_id} className={`cart-item${item.orderable === false ? " cart-item-blocked" : ""}`}>
                      <div className="cart-item-main">
                        <div className="cart-item-top">
                          <strong>{item.name}</strong>
                          <span className="cart-item-total">{rupees(item.line_total)}</span>
                        </div>
                        <div className="cart-item-meta">
                          <span className={`veg-dot veg-${item.veg_type || "veg"}`} title={vegLabel(item.veg_type)} />
                          <span className="muted small">
                            {rupees(item.unit_price)} each{item.jain_friendly ? " · Jain-friendly" : ""}
                          </span>
                        </div>
                        {(item.allergens || []).length > 0 ? (
                          <div className="tag-row">
                            {(item.allergens || []).map((a) => (
                              <span key={a} className="tag tag-allergen">
                                {allergenLabel(a)}
                              </span>
                            ))}
                          </div>
                        ) : null}
                        {blockedReasons.length > 0 ? (
                          <p className="inline-error">{blockedReasons.map((r) => r.message).join(" ")}</p>
                        ) : null}
                      </div>
                      <div className="qty-control" aria-label={`Quantity for ${item.name}`}>
                        <button
                          type="button"
                          className="qty-btn"
                          onClick={() => void changeQty(item, item.quantity - 1)}
                          disabled={busy}
                          aria-label={item.quantity === 1 ? `Remove ${item.name}` : `Decrease ${item.name}`}
                        >
                          {item.quantity === 1 ? <IconTrash size={14} /> : <IconMinus size={14} />}
                        </button>
                        <span className="qty-value">{item.quantity}</span>
                        <button
                          type="button"
                          className="qty-btn"
                          onClick={() => void changeQty(item, item.quantity + 1)}
                          disabled={busy || item.quantity >= 20}
                          aria-label={`Increase ${item.name}`}
                        >
                          <IconPlus size={14} />
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>

              <div className="cart-summary-card">
                <div className="summary-row">
                  <span>Subtotal</span>
                  <span>{rupees(cart?.subtotal)}</span>
                </div>
                <div className="summary-row muted">
                  <span>Delivery fee</span>
                  <span>{rupees(0)}</span>
                </div>
                <div className="summary-row muted">
                  <span>Taxes</span>
                  <span>{rupees(0)}</span>
                </div>
                <div className="summary-row total">
                  <span>Total</span>
                  <span>{rupees(cart?.total)}</span>
                </div>
              </div>

              {cart?.delivery_address ? (
                <p className="cart-address muted small">
                  <IconMapPin size={14} /> Deliver to {cart.delivery_address}
                </p>
              ) : null}
            </>
          )}
        </div>

        {!isEmpty ? (
          <div className="drawer-footer">
            <Link
              href="/chat?prompt=preview%20my%20order"
              className="btn btn-primary btn-block"
              onClick={closeCart}
            >
              Review &amp; confirm in chat <IconArrowRight size={16} />
            </Link>
            <div className="drawer-footer-row">
              <span className="muted tiny">Prices come from the catalog database. Nothing is ordered until you confirm a preview.</span>
              <button type="button" className="link-button danger" onClick={() => void clearCart()} disabled={clearing}>
                {clearing ? "Clearing…" : "Clear cart"}
              </button>
            </div>
          </div>
        ) : null}
      </aside>
    </div>
  );
}
