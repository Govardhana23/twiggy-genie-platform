"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  IconAlert,
  IconArrowRight,
  IconCart,
  IconChevronRight,
  IconClock,
  IconFood,
  IconLock,
  IconMapPin,
  IconReceipt,
  IconRefresh,
  IconX,
} from "@/components/Icons";
import { OrderTimeline, StatusPill } from "@/components/OrderTimeline";
import { RequireAuth } from "@/components/RequireAuth";
import { useApp } from "@/components/Providers";
import { api, errorMessage } from "@/lib/api";
import { dateTime, rupees, vegLabel } from "@/lib/format";
import type { Order } from "@/lib/types";

const FINAL_STATUSES = new Set(["DELIVERED", "CANCELLED"]);

export default function OrdersPage() {
  return (
    <RequireAuth>
      <OrdersView />
    </RequireAuth>
  );
}

function OrdersView() {
  const { toast } = useApp();
  const [orders, setOrders] = useState<Order[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Order | null>(null);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelBusy, setCancelBusy] = useState(false);
  const selectedRef = useRef<string | null>(null);

  const loadDetail = useCallback(async (orderId: string, quiet = false) => {
    if (!quiet) setDetailLoading(true);
    try {
      const fresh = await api.trackOrder(orderId);
      if (selectedRef.current !== orderId) return;
      setDetail(fresh);
      setOrders((prev) => prev.map((o) => (o.order_id === orderId ? fresh : o)));
    } catch (err) {
      if (!quiet) toast(errorMessage(err), "error");
    } finally {
      if (!quiet) setDetailLoading(false);
    }
  }, [toast]);

  const selectOrder = useCallback((orderId: string, updateUrl = true) => {
    selectedRef.current = orderId;
    setSelectedId(orderId);
    setDetail(null);
    setCancelOpen(false);
    setCancelReason("");
    if (updateUrl && typeof window !== "undefined") {
      window.history.replaceState(null, "", `/orders?focus=${encodeURIComponent(orderId)}`);
    }
  }, []);

  // Initial load: order list + focus from URL.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await api.listOrders();
        if (cancelled) return;
        const list = res.orders || [];
        setOrders(list);
        const params = new URLSearchParams(window.location.search);
        const focus = params.get("focus") || params.get("order");
        const initial = list.find((o) => o.order_id === focus) || list[0];
        if (initial) {
          selectedRef.current = initial.order_id;
          setSelectedId(initial.order_id);
          setDetail(initial);
        }
      } catch (err) {
        if (!cancelled) setError(errorMessage(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // Fetch fresh tracking details whenever the selection changes.
  useEffect(() => {
    if (!selectedId) return;
    void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  // Poll active orders; the backend's elapsed-time simulator advances on reads.
  useEffect(() => {
    if (!selectedId || !detail || FINAL_STATUSES.has(detail.status)) return;
    const timer = window.setInterval(() => {
      void loadDetail(selectedId, true);
    }, 8000);
    return () => window.clearInterval(timer);
  }, [selectedId, detail, loadDetail]);

  async function confirmCancel() {
    if (!detail || cancelBusy) return;
    setCancelBusy(true);
    try {
      const updated = await api.cancelOrder(detail.order_id, cancelReason.trim() || undefined);
      setDetail(updated);
      setOrders((prev) => prev.map((o) => (o.order_id === updated.order_id ? updated : o)));
      setCancelOpen(false);
      setCancelReason("");
      toast(`Order ${updated.order_id} cancelled.`, "success");
    } catch (err) {
      toast(errorMessage(err), "error");
      void loadDetail(detail.order_id, true);
    } finally {
      setCancelBusy(false);
    }
  }

  async function manualRefresh() {
    try {
      const res = await api.listOrders();
      setOrders(res.orders || []);
      if (selectedId) await loadDetail(selectedId, true);
      toast("Orders refreshed.", "info");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  const activeCount = orders.filter((o) => !FINAL_STATUSES.has(o.status)).length;
  const deliveredCount = orders.filter((o) => o.status === "DELIVERED").length;
  const cancelledCount = orders.filter((o) => o.status === "CANCELLED").length;

  return (
    <div className="page orders-page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Order desk</span>
          <h1>Your orders</h1>
          <p>Track live simulated status, inspect the timeline and cancel while the kitchen still allows it.</p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => void manualRefresh()}>
          <IconRefresh size={16} /> Refresh
        </button>
      </header>

      {error ? (
        <div className="notice notice-error" role="alert">
          <IconAlert size={16} /> {error}
        </div>
      ) : null}

      {loading ? (
        <div className="page-loader">
          <span className="spinner" aria-hidden="true" />
          <span>Fetching your orders…</span>
        </div>
      ) : orders.length === 0 && !error ? (
        <div className="empty-state-card">
          <span className="empty-icon">
            <IconReceipt size={28} />
          </span>
          <h2>No orders yet</h2>
          <p>Tell Genie what you&apos;re craving. You&apos;ll review a preview and explicitly confirm before anything is placed.</p>
          <Link href="/chat" className="btn btn-primary btn-lg">
            <IconCart size={17} /> Start an order in chat <IconArrowRight size={16} />
          </Link>
        </div>
      ) : (
        <>
          <div className="orders-stats">
            <div className="stat-card">
              <span className="eyebrow">Total orders</span>
              <strong>{orders.length}</strong>
            </div>
            <div className="stat-card">
              <span className="eyebrow">Active</span>
              <strong>{activeCount}</strong>
            </div>
            <div className="stat-card">
              <span className="eyebrow">Delivered</span>
              <strong>{deliveredCount}</strong>
            </div>
            <div className="stat-card">
              <span className="eyebrow">Cancelled</span>
              <strong>{cancelledCount}</strong>
            </div>
          </div>

          <div className="orders-layout">
            <div className="orders-list-panel" aria-label="Order history">
              <ul className="order-list">
                {orders.map((o) => {
                  const active = o.order_id === selectedId;
                  const previewItems = (o.items || [])
                    .slice(0, 2)
                    .map((i) => `${i.quantity}× ${i.name}`)
                    .join(", ");
                  return (
                    <li key={o.order_id}>
                      <button
                        type="button"
                        className={`order-list-item${active ? " active" : ""}`}
                        onClick={() => selectOrder(o.order_id)}
                        aria-current={active ? "true" : undefined}
                      >
                        <div className="order-list-top">
                          <strong>{o.restaurant_name}</strong>
                          <StatusPill status={o.status} />
                        </div>
                        <span className="order-list-id">{o.order_id}</span>
                        <span className="order-list-items">
                          {previewItems}
                          {(o.items?.length || 0) > 2 ? ` +${(o.items?.length || 0) - 2} more` : ""}
                        </span>
                        <div className="order-list-bottom">
                          <span>{rupees(o.total)}</span>
                          <span>{dateTime(o.placed_at)}</span>
                        </div>
                        <IconChevronRight size={16} className="order-list-chev" />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>

            <div className="order-detail-panel" aria-live="polite">
              {!detail || detailLoading ? (
                <div className="page-loader page-loader-inline">
                  <span className="spinner" aria-hidden="true" />
                  <span>Syncing order status…</span>
                </div>
              ) : (
                <OrderDetail
                  order={detail}
                  onRefresh={() => void loadDetail(detail.order_id, false)}
                  cancelOpen={cancelOpen}
                  setCancelOpen={setCancelOpen}
                  cancelReason={cancelReason}
                  setCancelReason={setCancelReason}
                  cancelBusy={cancelBusy}
                  onConfirmCancel={() => void confirmCancel()}
                />
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function OrderDetail({
  order,
  onRefresh,
  cancelOpen,
  setCancelOpen,
  cancelReason,
  setCancelReason,
  cancelBusy,
  onConfirmCancel,
}: {
  order: Order;
  onRefresh: () => void;
  cancelOpen: boolean;
  setCancelOpen: (open: boolean) => void;
  cancelReason: string;
  setCancelReason: (value: string) => void;
  cancelBusy: boolean;
  onConfirmCancel: () => void;
}) {
  const timeline = order.timeline || order.events || [];
  const isFinal = FINAL_STATUSES.has(order.status);
  const progress = Math.max(0, Math.min(100, order.progress_percent ?? 0));
  const cancellable = !!order.cancellable && order.status !== "CANCELLED";

  return (
    <article className="order-detail">
      <header className="order-detail-head">
        <div className="order-detail-title">
          <span className="eyebrow">Order {order.order_id}</span>
          <h2>{order.restaurant_name}</h2>
          <div className="order-detail-meta">
            <StatusPill status={order.status} />
            {order.restaurant?.cuisine ? <span className="pill pill-muted">{order.restaurant.cuisine}</span> : null}
            {order.restaurant?.city ? <span className="pill pill-muted">{order.restaurant.city}</span> : null}
            {order.status !== "CANCELLED" && order.status !== "DELIVERED" ? (
              <span className="pill pill-muted">
                <IconClock size={12} /> ETA {order.eta_minutes} min
              </span>
            ) : null}
            {order.high_value_acknowledged ? (
              <span className="pill pill-gold">
                <IconLock size={12} /> High-value confirmed
              </span>
            ) : null}
          </div>
        </div>
        <div className="order-detail-actions">
          <button type="button" className="icon-button" onClick={onRefresh} aria-label="Refresh order status" title="Refresh status">
            <IconRefresh size={17} />
          </button>
          {cancellable && !cancelOpen ? (
            <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setCancelOpen(true)}>
              <IconX size={15} /> Cancel order
            </button>
          ) : null}
        </div>
      </header>

      {order.status === "CANCELLED" ? (
        <div className="notice notice-error">
          <IconAlert size={16} />
          <span>
            This order was cancelled{order.cancelled_at ? ` on ${dateTime(order.cancelled_at)}` : ""}.
            {order.cancellation_reason ? ` Reason: ${order.cancellation_reason}` : ""}
          </span>
        </div>
      ) : (
        <div className="progress-wrap" aria-label={`Order progress ${progress}%`}>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${progress}%` }} />
          </div>
          <div className="progress-labels">
            <span>Placed</span>
            <span>Accepted</span>
            <span>Preparing</span>
            <span>On the way</span>
            <span>Delivered</span>
          </div>
        </div>
      )}

      {cancelOpen ? (
        <div className="cancel-panel" role="region" aria-label="Cancel order">
          <div className="cancel-panel-head">
            <strong>Cancel this order?</strong>
            <span className="muted small">This cannot be undone. Cancellation is only allowed before the order goes out for delivery.</span>
          </div>
          <input
            type="text"
            className="input input-sm"
            value={cancelReason}
            onChange={(e) => setCancelReason(e.target.value)}
            placeholder="Reason (optional), e.g. changed my mind"
            maxLength={200}
            aria-label="Cancellation reason"
          />
          <div className="cancel-panel-actions">
            <button type="button" className="btn btn-danger btn-sm" onClick={onConfirmCancel} disabled={cancelBusy}>
              {cancelBusy ? "Cancelling…" : "Confirm cancellation"}
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setCancelOpen(false)} disabled={cancelBusy}>
              Keep order
            </button>
          </div>
        </div>
      ) : null}

      <div className="order-detail-grid">
        <div className="order-detail-main">
          <section className="detail-card">
            <div className="detail-card-head">
              <h3>Timeline</h3>
              {!isFinal ? <span className="muted tiny">Auto-refreshes every 8s · simulator advances every 30s</span> : null}
            </div>
            <OrderTimeline events={timeline} status={order.status} />
          </section>

          <section className="detail-card">
            <div className="detail-card-head">
              <h3>Items</h3>
              <span className="muted tiny">
                {order.item_count} item{order.item_count === 1 ? "" : "s"}
              </span>
            </div>
            <ul className="order-items">
              {(order.items || []).map((item) => (
                <li key={item.dish_id} className="order-item">
                  <span className={`veg-dot veg-${item.veg_type || "veg"}`} title={vegLabel(item.veg_type)} />
                  <div className="order-item-body">
                    <div className="order-item-top">
                      <strong>{item.name}</strong>
                      <span>{rupees(item.line_total)}</span>
                    </div>
                    <span className="muted small">
                      {item.quantity} × {rupees(item.unit_price)}
                      {item.jain_friendly ? " · Jain-friendly" : ""}
                      {typeof item.spice_level === "number" && item.spice_level > 0 ? ` · spice ${item.spice_level}/5` : ""}
                    </span>
                    {(item.allergens || []).length > 0 ? (
                      <div className="tag-row">
                        {(item.allergens || []).map((a) => (
                          <span key={a} className="tag tag-allergen">{a.replace(/_/g, " ")}</span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </div>

        <aside className="order-detail-side">
          <section className="detail-card bill-card">
            <h3>Bill</h3>
            <div className="summary-row">
              <span>Subtotal</span>
              <span>{rupees(order.subtotal)}</span>
            </div>
            <div className="summary-row muted">
              <span>Delivery fee</span>
              <span>{rupees(order.delivery_fee)}</span>
            </div>
            <div className="summary-row muted">
              <span>Tax</span>
              <span>{rupees(order.tax)}</span>
            </div>
            <div className="summary-row total">
              <span>Total paid</span>
              <span>{rupees(order.total)}</span>
            </div>
            <p className="muted tiny">Simulated payment · no real charge.</p>
          </section>

          <section className="detail-card">
            <h3>Delivery</h3>
            <p className="detail-line">
              <IconMapPin size={15} />
              <span>{order.delivery_address}</span>
            </p>
            <p className="detail-line">
              <IconFood size={15} />
              <span>
                {order.restaurant_name}
                {order.restaurant?.open_hours ? ` · ${order.restaurant.open_hours}` : ""}
              </span>
            </p>
            <p className="detail-line">
              <IconClock size={15} />
              <span>
                Placed {dateTime(order.placed_at)}
                {order.simulation?.estimated_delivery_at ? ` · estimated arrival ${dateTime(order.simulation.estimated_delivery_at)}` : ""}
              </span>
            </p>
          </section>

          <section className="detail-card">
            <h3>Record</h3>
            <dl className="record-list">
              <div>
                <dt>Order ID</dt>
                <dd className="mono">{order.order_id}</dd>
              </div>
              {order.confirmation_id ? (
                <div>
                  <dt>Confirmation</dt>
                  <dd className="mono">{order.confirmation_id}</dd>
                </div>
              ) : null}
              <div>
                <dt>Restaurant</dt>
                <dd>{order.restaurant_id}</dd>
              </div>
              <div>
                <dt>Status</dt>
                <dd>{order.status}</dd>
              </div>
            </dl>
          </section>
        </aside>
      </div>
    </article>
  );
}
