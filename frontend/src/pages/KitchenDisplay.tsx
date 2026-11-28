
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiRequest } from "../api/apiClient";
import { chooseRestaurantId, storeSelectedRestaurantId } from "../api/restaurantSelection";

type ApiStatus =
  | "PENDING"
  | "CONFIRMED"
  | "PREPARING"
  | "READY"
  | "COMPLETED"
  | "CANCELLED";

type Filter =
  | "All"
  | "New"
  | "Confirmed"
  | "Preparing"
  | "Ready"
  | "Completed";

type ApiOrderItem = {
  id?: number;
  item_name?: string;
  menu_item_name?: string;
  name?: string;
  quantity: number;
  note?: string;
};

type ApiOrder = {
  id: number;
  order_number: string;
  display_order_number: string | null;
  restaurant?: number;
  restaurant_name?: string;
  order_type: "DINE_IN" | "TAKEAWAY" | string;
  table_number?: string | number | null;
  status: ApiStatus;
  items: ApiOrderItem[];
  created_at: string;
  updated_at?: string;
};
type Restaurant = { id: number; name: string; is_active: boolean };

type KitchenOrder = {
  id: number;
  orderNumber: string;
  customer: string;
  items: { name: string; quantity: number; note?: string }[];
  status: ApiStatus;
  createdAt: number;
  orderType: string;
};

const statusLabels: Record<ApiStatus, string> = {
  PENDING: "New",
  CONFIRMED: "Confirmed",
  PREPARING: "Preparing",
  READY: "Ready",
  COMPLETED: "Completed",
  CANCELLED: "Cancelled",
};

const statusStyles: Record<ApiStatus, string> = {
  PENDING: "bg-blue-50 text-blue-700",
  CONFIRMED: "bg-indigo-50 text-indigo-700",
  PREPARING: "bg-amber-50 text-amber-700",
  READY: "bg-emerald-50 text-emerald-700",
  COMPLETED: "bg-slate-100 text-slate-600",
  CANCELLED: "bg-red-50 text-red-700",
};

const allowedNextStatus: Partial<Record<ApiStatus, ApiStatus>> = {
  PENDING: "CONFIRMED",
  CONFIRMED: "PREPARING",
  PREPARING: "READY",
  READY: "COMPLETED",
};

const actionLabels: Partial<Record<ApiStatus, string>> = {
  PENDING: "Confirm Order",
  CONFIRMED: "Start Preparing",
  PREPARING: "Mark Ready",
  READY: "Complete Order",
};

function mapOrder(order: ApiOrder): KitchenOrder {
  const createdTime = new Date(order.created_at).getTime();

  return {
    id: order.id,
    orderNumber:
      order.display_order_number ??
      order.order_number.replaceAll("-", "").slice(0, 8).toUpperCase(),
    customer:
      order.order_type === "TAKEAWAY"
        ? "Takeaway"
        : order.table_number != null
          ? `Table ${order.table_number}`
          : order.restaurant_name || "Dine-in",
    items: (order.items ?? []).map((item) => ({
      name: item.item_name || item.menu_item_name || item.name || "Menu item",
      quantity: item.quantity,
      note: item.note,
    })),
    status: order.status,
    createdAt: Number.isNaN(createdTime) ? Date.now() : createdTime,
    orderType:
      order.order_type === "TAKEAWAY" ? "Takeaway" : "Dine-in",
  };
}

export default function KitchenDisplay() {
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [restaurantId, setRestaurantId] = useState<number | null>(null);
  const [orders, setOrders] = useState<KitchenOrder[]>([]);
  const [filter, setFilter] = useState<Filter>("All");
  const [search, setSearch] = useState("");
  const [showCompleted, setShowCompleted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [updatingIds, setUpdatingIds] = useState<number[]>([]);
  const [wsConnected, setWsConnected] = useState(false);
  const [currentTime, setCurrentTime] = useState(() => Date.now());
  const requestId = useRef(0);

  const fetchOrders = useCallback(async (showLoading = false) => {
    if (!restaurantId) return;
    const activeRequestId = ++requestId.current;
    if (showLoading) setLoading(true);

    try {
      const data = await apiRequest<ApiOrder[]>(
        `/orders/?restaurant_id=${restaurantId}`,
      );

      if (!Array.isArray(data)) {
        throw new Error("Unexpected orders response from the server.");
      }

      if (activeRequestId !== requestId.current) return;
      setOrders(data.map(mapOrder));
      setError("");
    } catch (err) {
      if (activeRequestId !== requestId.current) return;
      setError(
        err instanceof Error
          ? err.message
          : "Unable to connect to the backend.",
      );
    } finally {
      if (activeRequestId === requestId.current) setLoading(false);
    }
  }, [restaurantId]);

  useEffect(() => {
    let active = true;
    void apiRequest<Restaurant[]>("/restaurants/?include_inactive=true")
      .then((data) => {
        if (!active) return;
        const activeRestaurants = data.filter((restaurant) => restaurant.is_active);
        setRestaurants(activeRestaurants);
        setRestaurantId(chooseRestaurantId(activeRestaurants));
        if (activeRestaurants.length === 0) setLoading(false);
      })
      .catch((requestError: unknown) => {
        if (!active) return;
        setError(
          requestError instanceof Error
            ? requestError.message
            : "Unable to load restaurant access for live orders.",
        );
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!restaurantId) return;
    let disposed = false;
    let reconnectTimer: number | undefined;
    let socket: WebSocket | undefined;

    function connect() {
      if (disposed) return;
      const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(
        `${scheme}//${window.location.host}/ws/orders/?restaurant_id=${restaurantId}`,
      );

      socket.onopen = () => {
        if (disposed) return;
        setWsConnected(true);
        void fetchOrders();
      };

      socket.onmessage = (message: MessageEvent) => {
        if (disposed) return;
        try {
          const event = JSON.parse(message.data) as {
            event: string;
            order: ApiOrder;
          };

          if (
            (event.event === "order.created" ||
              event.event === "order.updated") &&
            event.order
          ) {
            if (event.order.restaurant !== restaurantId) return;
            const updatedOrder = mapOrder(event.order);

            setOrders((previousOrders) => {
              const exists = previousOrders.some(
                (order) => order.id === updatedOrder.id,
              );

              if (exists) {
                return previousOrders.map((order) =>
                  order.id === updatedOrder.id ? updatedOrder : order,
                );
              }

              return [updatedOrder, ...previousOrders];
            });
          }
        } catch (error) {
          console.error("Invalid WebSocket message:", error);
        }
      };

      socket.onclose = (event) => {
        if (disposed) return;
        setWsConnected(false);

        if (
          event.code !== 4401 &&
          event.code !== 4403 &&
          event.code !== 1008
        ) {
          reconnectTimer = window.setTimeout(connect, 3000);
        }
      };

      socket.onerror = () => socket?.close();
    }

    const initialFetchTimer = window.setTimeout(() => {
      void fetchOrders(true);
    }, 0);
    connect();
    const pollTimer = window.setInterval(() => {
      if (!disposed) void fetchOrders();
    }, 30_000);

    return () => {
      disposed = true;
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer);
      window.clearTimeout(initialFetchTimer);
      window.clearInterval(pollTimer);
      socket?.close();
    };
  }, [fetchOrders, restaurantId]);

useEffect(() => {
  const timer = window.setInterval(() => {
    setCurrentTime(Date.now());
  }, 60_000);

  return () => window.clearInterval(timer);
}, []);

  const counts = useMemo(
    () => ({
      New: orders.filter((o) => o.status === "PENDING").length,
      Confirmed: orders.filter((o) => o.status === "CONFIRMED").length,
      Preparing: orders.filter((o) => o.status === "PREPARING").length,
      Ready: orders.filter((o) => o.status === "READY").length,
      Completed: orders.filter((o) => o.status === "COMPLETED").length,
    }),
    [orders],
  );

  const visibleOrders = useMemo(() => {
    const query = search.toLowerCase();

    return orders.filter((order) => {
      const matchesSearch =
        order.orderNumber.toLowerCase().includes(query) ||
        String(order.id).includes(query) ||
        order.customer.toLowerCase().includes(query) ||
        order.items.some((item) => item.name.toLowerCase().includes(query));

      const label = statusLabels[order.status];
      const matchesFilter = filter === "All" || label === filter;

      const matchesCompleted =
        showCompleted ||
        (order.status !== "COMPLETED" && order.status !== "CANCELLED");

      return matchesSearch && matchesFilter && matchesCompleted;
    });
  }, [orders, filter, search, showCompleted]);

  async function advanceOrder(order: KitchenOrder) {
    const nextStatus = allowedNextStatus[order.status];

    if (!nextStatus || updatingIds.includes(order.id)) return;

    setUpdatingIds((previous) => [...previous, order.id]);
    setError("");

    try {
      await apiRequest(`/orders/${order.id}/status/`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });

      // Refresh from the server so the database remains the source of truth.
      await fetchOrders();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Unable to update order status.",
      );
    } finally {
      setUpdatingIds((previous) =>
        previous.filter((id) => id !== order.id),
      );
    }
  }

  return (
    <div className="min-h-full space-y-8">
      {/* Canteen Kitchen Header */}
      <div className="relative overflow-hidden rounded-3xl border-2 border-amber-300 bg-white p-6 shadow-xl sm:p-8">
        <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-center">
          <div>
            <div className="flex items-center gap-2">
              <span className="h-3 w-3 rounded-full bg-emerald-500 animate-pulse" />
              <p className="text-xs font-black uppercase tracking-widest text-amber-700">
                RV College of Engineering • Kitchen Order Display (KDS)
              </p>
            </div>
            <h1 className="mt-2 text-3xl font-black text-slate-950 sm:text-4xl">
              Live Kitchen Orders
            </h1>
            <p className="mt-1 text-sm font-medium text-slate-600">
              Real-time kitchen order queue ·{" "}
              <span className="font-bold text-amber-700">
                {wsConnected ? "● Real-time Live Connection Active" : "Connecting to order socket..."}
              </span>
            </p>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <label className="text-xs font-bold uppercase tracking-wider text-slate-600">
              Kitchen Outlet
              <select
                aria-label="Select restaurant"
                value={restaurantId ?? ""}
                disabled={restaurants.length === 0}
                onChange={(event) => {
                  const selectedId = Number(event.target.value);
                  requestId.current += 1;
                  setOrders([]);
                  setLoading(true);
                  setError("");
                  setWsConnected(false);
                  storeSelectedRestaurantId(selectedId);
                  setRestaurantId(selectedId);
                }}
                className="mt-1 block min-w-56 rounded-2xl border-2 border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-900 outline-none focus:border-amber-500 shadow-sm"
              >
                {restaurants.map((restaurant) => (
                  <option key={restaurant.id} value={restaurant.id}>{restaurant.name}</option>
                ))}
              </select>
            </label>

            <button
              type="button"
              onClick={() => void fetchOrders(true)}
              disabled={!restaurantId || loading}
              className="rounded-2xl border-2 border-white/20 bg-slate-800 px-5 py-3.5 text-sm font-black text-white hover:bg-slate-700 disabled:opacity-50"
            >
              {loading ? "Loading..." : "🔄 Refresh"}
            </button>
          </div>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border-2 border-rose-500 bg-rose-950/80 p-5 text-sm font-bold text-rose-300 shadow-xl backdrop-blur-xl"
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void fetchOrders(true)}
            className="font-black underline"
          >
            Retry
          </button>
        </div>
      )}

      {/* 10-Foot Distance Metric Badges */}
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-5">
        {(
          [
            ["New Orders", counts.New, "border-sky-300 bg-sky-50 text-sky-800", "text-sky-700"],
            ["Confirmed", counts.Confirmed, "border-indigo-300 bg-indigo-50 text-indigo-800", "text-indigo-700"],
            ["Preparing Now", counts.Preparing, "border-amber-300 bg-amber-50 text-amber-900", "text-amber-700"],
            ["Ready to Serve", counts.Ready, "border-emerald-300 bg-emerald-50 text-emerald-900", "text-emerald-700"],
            ["Completed Today", counts.Completed, "border-slate-200 bg-slate-50 text-slate-700", "text-slate-800"],
          ] as const
        ).map(([label, count, style, numStyle]) => (
          <div key={label} className={`rounded-3xl border-2 p-6 shadow-sm ${style}`}>
            <p className="text-xs font-black uppercase tracking-wider">{label}</p>
            <p className={`mt-2 text-4xl sm:text-5xl font-black ${numStyle}`}>{count}</p>
          </div>
        ))}
      </div>

      {/* Filter and Search Bar */}
      <section className="rounded-3xl border-2 border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-wrap gap-2">
            {(
              ["All", "New", "Confirmed", "Preparing", "Ready", "Completed"] as Filter[]
            ).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setFilter(item)}
                className={`rounded-2xl px-5 py-3 text-sm font-black transition ${
                  filter === item
                    ? "bg-gradient-to-r from-amber-500 to-orange-500 text-white shadow-md"
                    : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-100"
                }`}
              >
                {item}
              </button>
            ))}
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <label className="flex items-center gap-2 text-sm font-bold text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={showCompleted}
                onChange={(event) => setShowCompleted(event.target.checked)}
                className="h-5 w-5 rounded accent-amber-500"
              />
              Show completed
            </label>

            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search token # or dish..."
              aria-label="Search kitchen orders"
              className="w-full rounded-2xl border-2 border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-900 outline-none focus:border-amber-500 sm:w-72"
            />
          </div>
        </div>
      </section>

      {loading ? (
        <div className="rounded-3xl border-2 border-slate-200 bg-white p-16 text-center text-xl font-bold text-slate-500 shadow-sm">
          Loading orders from POS queue...
        </div>
      ) : visibleOrders.length === 0 ? (
        <div className="rounded-3xl border-2 border-dashed border-slate-300 bg-white p-16 text-center shadow-sm">
          <div className="text-5xl">🍳</div>
          <h2 className="mt-4 text-2xl font-black text-slate-900">No Kitchen Tickets Pending</h2>
          <p className="mt-2 text-sm text-slate-500">
            Orders created at the touch kiosk or POS will appear here automatically.
          </p>
        </div>
      ) : (
        <div className="grid gap-6 md:grid-cols-2 2xl:grid-cols-3">
          {visibleOrders.map((order) => {
            const elapsedMinutes = Math.max(
              0,
              Math.floor((currentTime - order.createdAt) / 60_000),
            );
            const isActiveOrder =
              order.status !== "READY" &&
              order.status !== "COMPLETED" &&
              order.status !== "CANCELLED";
            const urgency = isActiveOrder
              ? elapsedMinutes >= 10
                ? "urgent"
                : elapsedMinutes >= 5
                  ? "warning"
                  : "normal"
              : "normal";

            const actionLabel = actionLabels[order.status];

            return (
              <article
                key={order.id}
                className={`overflow-hidden rounded-3xl border-2 bg-white shadow-md transition duration-200 ${
                  urgency === "urgent"
                    ? "border-rose-400 shadow-rose-100"
                    : urgency === "warning"
                      ? "border-amber-400 shadow-amber-100"
                      : "border-slate-200"
                }`}
              >
                {/* 10-Foot Token Card Header */}
                <div className="flex items-start justify-between gap-4 border-b border-slate-200 p-6 bg-slate-50/50">
                  <div>
                    <p className="text-xs font-black uppercase tracking-widest text-slate-500">
                      TOKEN NUMBER
                    </p>
                    <p className="mt-1 break-all font-mono text-3xl sm:text-4xl font-black text-amber-700">
                      #{order.orderNumber}
                    </p>
                    <p className="mt-1 text-sm font-bold text-slate-700">
                      {order.customer}
                    </p>
                  </div>

                  <div className="flex flex-col items-end gap-2">
                    <span
                      className={`shrink-0 rounded-2xl px-4 py-2 text-xs font-black uppercase tracking-wider shadow-sm ${statusStyles[order.status]}`}
                    >
                      {statusLabels[order.status]}
                    </span>

                    <span
                      className={`rounded-xl px-3 py-1 text-xs font-black ${
                        urgency === "urgent"
                          ? "bg-rose-100 border border-rose-300 text-rose-800 animate-pulse"
                          : urgency === "warning"
                            ? "bg-amber-100 border border-amber-300 text-amber-800"
                            : "bg-slate-100 text-slate-700"
                      }`}
                    >
                      ⏱ {elapsedMinutes}m ago
                    </span>
                  </div>
                </div>

                <div className="space-y-5 p-6">
                  {/* Dining Type Chip */}
                  <div className="flex items-center gap-2">
                    <span className="rounded-xl border border-slate-200 bg-slate-100 px-3 py-1.5 text-xs font-black uppercase tracking-wider text-amber-800">
                      {order.orderType}
                    </span>
                  </div>

                  {/* 10-Foot High Visibility Items List */}
                  <div>
                    <p className="mb-3 text-xs font-black uppercase tracking-widest text-slate-500">
                      Kitchen Items ({order.items.reduce((acc, i) => acc + i.quantity, 0)})
                    </p>

                    <div className="space-y-3">
                      {order.items.map((item, index) => (
                        <div
                          key={`${item.name}-${index}`}
                          className="flex items-center gap-4 rounded-2xl border border-slate-200 bg-slate-50 p-3.5 shadow-sm"
                        >
                          <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-amber-500 text-xl font-black text-white shadow-sm">
                            {item.quantity}x
                          </span>
                          <div className="min-w-0">
                            <p className="text-lg font-black text-slate-900 leading-snug">
                              {item.name}
                            </p>
                            {item.note && (
                              <p className="mt-1 text-xs font-bold text-amber-800">
                                Note: {item.note}
                              </p>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Action Button: 10-Foot Giant Button */}
                  {order.status === "COMPLETED" || order.status === "CANCELLED" ? (
                    <div className="rounded-2xl border border-slate-200 bg-slate-100 px-4 py-4 text-center text-sm font-black text-slate-500">
                      ✓ Order {statusLabels[order.status]}
                    </div>
                  ) : (
                    <button
                      type="button"
                      disabled={!actionLabel || updatingIds.includes(order.id)}
                      onClick={() => void advanceOrder(order)}
                      className={`w-full rounded-2xl py-4 text-lg font-black transition active:scale-95 shadow-xl disabled:cursor-not-allowed disabled:opacity-50 ${
                        order.status === "PENDING" || order.status === "CONFIRMED"
                          ? "bg-gradient-to-r from-amber-500 to-orange-500 text-slate-950 shadow-amber-500/30 hover:brightness-110"
                          : order.status === "PREPARING"
                            ? "bg-gradient-to-r from-emerald-500 to-teal-500 text-slate-950 shadow-emerald-500/30 hover:brightness-110"
                            : "bg-slate-800 text-white hover:bg-slate-700"
                      }`}
                    >
                      {updatingIds.includes(order.id)
                        ? "Updating..."
                        : `${actionLabel} →`}
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      <p className="text-center text-xs text-slate-400">
        Kitchen Display System ·{" "}
        {wsConnected ? "WebSocket connected" : "WebSocket disconnected"}
      </p>
    </div>
  );
}
