import { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../api/apiClient";
import { chooseRestaurantId, storeSelectedRestaurantId } from "../api/restaurantSelection";

type OrderStatus = "PENDING" | "CONFIRMED" | "PREPARING" | "READY" | "COMPLETED" | "CANCELLED";
type StatusFilter = "All" | OrderStatus;
type Restaurant = { id: string; name: string; is_active: boolean };
type ApiOrder = {
  id: string;
  order_number: string;
  display_order_number: string | null;
  restaurant: string;
  order_type: "DINE_IN" | "TAKEAWAY";
  table_number: string;
  status: OrderStatus;
  payment_status: "PENDING" | "PAID" | "FAILED";
  total_amount: string;
  items: { id: string; item_name: string; quantity: number; unit_price: string }[];
  created_at: string;
};
type Order = {
  id: string;
  displayId: string;
  items: string[];
  total: number;
  status: OrderStatus;
  paid: boolean;
  time: string;
  type: string;
};

const statuses: StatusFilter[] = [
  "All",
  "PENDING",
  "CONFIRMED",
  "PREPARING",
  "READY",
  "COMPLETED",
  "CANCELLED",
];

const statusLabels: Record<OrderStatus, string> = {
  PENDING: "Pending",
  CONFIRMED: "Confirmed",
  PREPARING: "Preparing",
  READY: "Ready",
  COMPLETED: "Completed",
  CANCELLED: "Cancelled",
};

const statusStyles: Record<OrderStatus, string> = {
  PENDING: "bg-amber-50 text-amber-700 ring-amber-200",
  CONFIRMED: "bg-indigo-50 text-indigo-700 ring-indigo-200",
  PREPARING: "bg-blue-50 text-blue-700 ring-blue-200",
  READY: "bg-violet-50 text-violet-700 ring-violet-200",
  COMPLETED: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  CANCELLED: "bg-rose-50 text-rose-700 ring-rose-200",
};

const allowedTransitions: Record<OrderStatus, OrderStatus[]> = {
  PENDING: ["CONFIRMED", "CANCELLED"],
  CONFIRMED: ["PREPARING", "CANCELLED"],
  PREPARING: ["READY"],
  READY: ["COMPLETED"],
  COMPLETED: [],
  CANCELLED: [],
};

function mapOrder(order: ApiOrder): Order {
  return {
    id: order.id,
    displayId: order.display_order_number ?? order.order_number.slice(0, 8).toUpperCase(),
    items: order.items.map((item) => `${item.item_name} × ${item.quantity}`),
    total: Number(order.total_amount),
    status: order.status,
    paid: order.payment_status === "PAID",
    time: new Date(order.created_at).toLocaleString(),
    type: order.order_type === "DINE_IN"
      ? order.table_number ? `Dine-in · Table ${order.table_number}` : "Dine-in"
      : "Takeaway",
  };
}

function Orders() {
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [restaurantId, setRestaurantId] = useState<string | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [activeFilter, setActiveFilter] = useState<StatusFilter>("All");
  const [search, setSearch] = useState("");
  const [selectedOrder, setSelectedOrder] = useState<Order | null>(null);
  const [loadedRestaurantId, setLoadedRestaurantId] = useState<string | null>(null);
  const [loadingRestaurants, setLoadingRestaurants] = useState(true);
  const [updating, setUpdating] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void apiRequest<Restaurant[]>("/restaurants/?include_inactive=true")
      .then((data) => {
        if (!active) return;
        const activeRestaurants = data.filter((restaurant) => restaurant.is_active);
        setRestaurants(activeRestaurants);
        setRestaurantId(chooseRestaurantId(activeRestaurants));
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load restaurants.");
      })
      .finally(() => {
        if (active) setLoadingRestaurants(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!restaurantId) return;
    let active = true;
    const load = () => apiRequest<ApiOrder[]>(`/orders/?restaurant_id=${restaurantId}`)
      .then((data) => {
        if (!active) return;
        const mapped = data.map(mapOrder);
        setOrders(mapped);
        setSelectedOrder((selected) => mapped.find((order) => order.id === selected?.id) ?? null);
        setLoadedRestaurantId(restaurantId);
      })
      .catch((requestError: unknown) => {
        if (active) {
          setOrders([]);
          setError(requestError instanceof Error ? requestError.message : "Unable to load orders.");
          setLoadedRestaurantId(restaurantId);
        }
      });
    void load();
    // Refresh so payments confirmed automatically (bank SMS / gateway) show up.
    const timer = setInterval(() => void load(), 5000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [restaurantId]);

  const loadingOrders = Boolean(restaurantId && loadedRestaurantId !== restaurantId);
  const filteredOrders = useMemo(() => {
    const query = search.trim().toLowerCase();
    return orders.filter((order) => {
      const matchesStatus = activeFilter === "All" || order.status === activeFilter;
      const matchesSearch = order.displayId.toLowerCase().includes(query) ||
        order.items.some((item) => item.toLowerCase().includes(query));
      return matchesStatus && matchesSearch;
    });
  }, [orders, activeFilter, search]);

  function countStatus(status: OrderStatus) {
    return orders.filter((order) => order.status === status).length;
  }

  async function confirmPayment(order: Order) {
    setUpdating(true);
    setError("");
    try {
      const updated = await apiRequest<ApiOrder>(`/orders/${order.id}/payment/`, { method: "POST" });
      const mapped = mapOrder(updated);
      setOrders((current) => current.map((item) => item.id === mapped.id ? mapped : item));
      setSelectedOrder(mapped);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to confirm payment.");
    } finally {
      setUpdating(false);
    }
  }

  async function updateStatus(order: Order, nextStatus: OrderStatus) {
    if (!restaurantId) return;
    setUpdating(true);
    setError("");
    try {
      const updated = await apiRequest<ApiOrder>(`/orders/${order.id}/status/`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      const mapped = mapOrder(updated);
      setOrders((current) => current.map((item) => item.id === mapped.id ? mapped : item));
      setSelectedOrder(mapped);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to update order status.");
    } finally {
      setUpdating(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
        <div>
          <p className="text-sm font-medium text-violet-600">ORDER MANAGEMENT</p>
          <h1 className="mt-2 text-2xl font-bold text-slate-900">Orders</h1>
          <p className="mt-1 text-sm text-slate-500">Review saved orders and apply valid status transitions.</p>
        </div>
        <label className="flex items-center gap-3 text-sm text-slate-600">
          Restaurant
          <select
            aria-label="Select restaurant"
            value={restaurantId ?? ""}
            disabled={loadingRestaurants || restaurants.length === 0}
            onChange={(event) => {
              setError("");
              const selectedId = event.target.value;
              storeSelectedRestaurantId(selectedId);
              setRestaurantId(selectedId);
            }}
            className="rounded-2xl border-2 border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-900 outline-none focus:border-amber-500 shadow-sm"
          >
            {restaurants.map((restaurant) => (
              <option key={restaurant.id} value={restaurant.id}>{restaurant.name}</option>
            ))}
          </select>
        </label>
      </div>

      {error && (
        <div role="alert" className="rounded-2xl border-2 border-rose-300 bg-rose-50 px-5 py-4 text-sm font-bold text-rose-800 shadow-md">
          {error}
        </div>
      )}
      {loadingOrders && <p role="status" className="text-sm font-bold text-amber-700">Loading orders queue…</p>}
      {!loadingRestaurants && restaurants.length === 0 && !error && (
        <p className="rounded-3xl border-2 border-slate-200 bg-white px-4 py-8 text-center text-slate-600 font-bold shadow-md">
          No restaurant access is available for this account.
        </p>
      )}

      {/* 10-Foot Distance Stats Cards */}
      <section className="grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-4">
        {[
          { label: "Total orders", value: orders.length, icon: "▤", style: "border-sky-200 bg-sky-50 text-sky-700" },
          { label: "Pending", value: countStatus("PENDING"), icon: "◷", style: "border-amber-200 bg-amber-50 text-amber-700" },
          { label: "Preparing", value: countStatus("PREPARING"), icon: "♨", style: "border-indigo-200 bg-indigo-50 text-indigo-700" },
          { label: "Completed", value: countStatus("COMPLETED"), icon: "✓", style: "border-emerald-200 bg-emerald-50 text-emerald-700" },
        ].map((stat) => (
          <article key={stat.label} className="rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-md transition hover:border-amber-400">
            <div className="flex items-center justify-between">
              <p className="text-xs font-black uppercase tracking-wider text-slate-500">{stat.label}</p>
              <span className={`flex h-11 w-11 items-center justify-center rounded-2xl text-xl font-bold border ${stat.style}`}>{stat.icon}</span>
            </div>
            <p className="mt-3 text-4xl font-black text-slate-900">{stat.value}</p>
          </article>
        ))}
      </section>

      {/* Orders Table Container */}
      <section className="overflow-hidden rounded-3xl border-2 border-slate-200 bg-white shadow-md">
        <div className="border-b border-slate-200 p-6 sm:p-7 bg-slate-50/50">
          <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-center">
            <div>
              <h2 className="text-xl font-black text-slate-900">All Canteen Orders</h2>
              <p className="mt-1 text-sm text-slate-600 font-medium">Search orders and manage their workflow status.</p>
            </div>
            <label className="relative block w-full lg:max-w-sm">
              <span className="absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400">⌕</span>
              <input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search token # or item name…"
                className="w-full rounded-2xl border-2 border-slate-300 bg-white py-3 pl-10 pr-4 text-sm font-bold text-slate-900 outline-none focus:border-amber-500"
              />
            </label>
          </div>
          <div className="mt-5 flex gap-2 overflow-x-auto pb-1">
            {statuses.map((status) => {
              const selected = activeFilter === status;
              return (
                <button
                  type="button"
                  key={status}
                  onClick={() => setActiveFilter(status)}
                  className={`shrink-0 rounded-2xl px-5 py-2.5 text-xs font-black uppercase tracking-wider transition ${selected ? "bg-gradient-to-r from-amber-500 to-orange-500 text-white font-black shadow-md" : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-100"}`}
                >
                  {status === "All" ? status : statusLabels[status]}
                  {status !== "All" && <span className="ml-2 font-black opacity-80">{countStatus(status)}</span>}
                </button>
              );
            })}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full min-w-[850px] text-left text-sm">
            <thead className="border-b-2 border-amber-300 bg-amber-50 text-xs font-black uppercase tracking-wider text-amber-900">
              <tr>
                <th className="px-6 py-4">Token #</th>
                <th className="px-6 py-4">Customer</th>
                <th className="px-6 py-4">Items</th>
                <th className="px-6 py-4">Type</th>
                <th className="px-6 py-4">Total</th>
                <th className="px-6 py-4">Status</th>
                <th className="px-6 py-4">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filteredOrders.map((order) => (
                <tr key={order.id} className="transition hover:bg-amber-50/40">
                  <td className="whitespace-nowrap px-6 py-4">
                    <p className="font-mono text-xl sm:text-2xl font-black text-amber-700">#{order.displayId}</p>
                    <p className="mt-0.5 text-xs text-slate-500 font-medium">{order.time}</p>
                  </td>
                  <td className="whitespace-nowrap px-6 py-4 font-bold text-slate-800">Kiosk / POS</td>
                  <td className="max-w-64 px-6 py-4 font-medium text-slate-700">{order.items.join(", ")}</td>
                  <td className="whitespace-nowrap px-6 py-4 font-bold text-amber-800">{order.type}</td>
                  <td className="whitespace-nowrap px-6 py-4 font-black text-emerald-700 text-base">
                    ₹{order.total.toFixed(2)}
                    <span className={`ml-2 rounded-full px-2 py-0.5 text-[10px] font-black uppercase ${order.paid ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-700"}`}>
                      {order.paid ? "Paid" : "Unpaid"}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-6 py-4">
                    <span className={`inline-flex rounded-2xl px-3.5 py-1.5 text-xs font-black uppercase tracking-wider ring-1 ring-inset ${statusStyles[order.status]}`}>
                      {statusLabels[order.status]}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-6 py-4">
                    <button
                      type="button"
                      onClick={() => setSelectedOrder(order)}
                      className="rounded-xl border border-slate-300 bg-white px-4 py-2 text-xs font-black text-amber-700 transition hover:bg-amber-50 hover:border-amber-400"
                    >
                      View details
                    </button>
                  </td>
                </tr>
              ))}
              {!loadingOrders && filteredOrders.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-6 py-16 text-center">
                    <p className="text-xl font-black text-slate-900">{orders.length ? "No orders found" : "No orders yet"}</p>
                    <p className="mt-1 text-sm text-slate-500">
                      {orders.length ? "Try another search or status filter." : "New customer and POS orders will appear here automatically."}
                    </p>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="border-t border-slate-200 px-6 py-4 text-xs font-bold text-slate-500">
          Showing {filteredOrders.length} of {orders.length} canteen orders
        </div>
      </section>

      {selectedOrder && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-md"
          onClick={() => setSelectedOrder(null)}
        >
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="order-modal-title"
            className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-3xl border-2 border-amber-300 bg-white p-7 shadow-2xl text-slate-900"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-4 border-b border-slate-200 pb-4">
              <div>
                <p className="text-xs font-black uppercase tracking-widest text-amber-600">Order details</p>
                <h2 id="order-modal-title" className="mt-1 text-3xl font-black text-amber-700 font-mono">#{selectedOrder.displayId}</h2>
                <p className="mt-1 text-xs text-slate-500 font-medium">{selectedOrder.time} · {selectedOrder.type}</p>
              </div>
              <button type="button" aria-label="Close order details" onClick={() => setSelectedOrder(null)} className="rounded-xl bg-slate-100 p-2 text-xl text-slate-600 hover:bg-slate-200">✕</button>
            </div>
            <div className="mt-6 space-y-5">
              <div>
                <p className="mb-3 text-xs font-black uppercase tracking-wider text-slate-700">Items Ordered</p>
                <ul className="space-y-2.5">
                  {selectedOrder.items.map((item) => (
                    <li key={item} className="flex items-center gap-3 rounded-2xl border border-slate-200 bg-slate-50 p-3 text-sm font-bold text-slate-900">
                      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-amber-100 text-amber-700 text-xs">🍽️</span>
                      {item}
                    </li>
                  ))}
                </ul>
              </div>
              <div className="flex items-center justify-between border-t border-slate-200 pt-4">
                <span className="font-bold text-slate-700">Total Bill Amount</span>
                <span className="text-2xl font-black text-emerald-700">₹{selectedOrder.total.toFixed(2)}</span>
              </div>
              <div className="flex items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-slate-50 p-3">
                <span className={`text-sm font-black ${selectedOrder.paid ? "text-emerald-700" : "text-rose-700"}`}>
                  {selectedOrder.paid ? "✓ Payment received" : "Payment not received yet"}
                </span>
                {!selectedOrder.paid && selectedOrder.status !== "CANCELLED" && (
                  <button
                    type="button"
                    disabled={updating}
                    onClick={() => void confirmPayment(selectedOrder)}
                    className="rounded-xl bg-emerald-600 px-4 py-2 text-xs font-black text-white transition hover:bg-emerald-500 disabled:opacity-50"
                  >
                    Mark payment received
                  </button>
                )}
              </div>
              <div>
                <label htmlFor="order-status" className="mb-2 block text-xs font-black uppercase tracking-wider text-slate-700">Update Order Workflow Status</label>
                <select
                  id="order-status"
                  value={selectedOrder.status}
                  disabled={updating || allowedTransitions[selectedOrder.status].length === 0}
                  onChange={(event) => void updateStatus(selectedOrder, event.target.value as OrderStatus)}
                  className="w-full rounded-2xl border-2 border-slate-300 bg-white px-4 py-3.5 text-sm font-bold text-slate-900 outline-none focus:border-amber-500 disabled:opacity-50"
                >
                  <option value={selectedOrder.status}>{statusLabels[selectedOrder.status]}</option>
                  {allowedTransitions[selectedOrder.status].map((status) => (
                    <option key={status} value={status}>{statusLabels[status]}</option>
                  ))}
                </select>
                <p className="mt-2 text-xs text-slate-500">
                  Status changes are immediately synced to Kitchen Display and Customer Kiosk.
                </p>
              </div>
            </div>
            <button type="submit" onClick={() => setSelectedOrder(null)} className="mt-6 w-full rounded-2xl bg-gradient-to-r from-amber-500 to-orange-500 py-4 text-base font-black text-white shadow-lg hover:brightness-105 active:scale-95 transition">
              Close Details
            </button>
          </section>
        </div>
      )}
    </div>
  );
}

export default Orders;
