import { isObjectId } from "../api/restaurantSelection";
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiRequest } from "../api/apiClient";

type Restaurant = { id: string; name: string };
type DisplayOrder = {
  public_number: string;
  status: "CONFIRMED" | "PREPARING" | "READY";
  created_at: string;
};
type DisplayResponse = {
  restaurant: Restaurant;
  orders: DisplayOrder[];
};
type ConnectionState = "connecting" | "connected" | "disconnected" | "reconnecting" | "polling";

const publicStatuses: DisplayOrder["status"][] = [
  "CONFIRMED",
  "PREPARING",
  "READY",
];

export default function LiveOrderDisplay() {
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [restaurantId, setRestaurantId] = useState<string | null>(() => {
    const rawId = new URLSearchParams(window.location.search).get("restaurant_id");
    return isObjectId(rawId) ? rawId : null;
  });
  const [orders, setOrders] = useState<DisplayOrder[]>([]);
  const [restaurantName, setRestaurantName] = useState("");
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [now, setNow] = useState(new Date());

  useEffect(() => {
    void apiRequest<Restaurant[]>("/public/restaurants/")
      .then((availableRestaurants) => {
        setRestaurants(availableRestaurants);
        setRestaurantId((current) =>
          current && availableRestaurants.some((restaurant) => restaurant.id === current)
            ? current
            : availableRestaurants[0]?.id ?? null,
        );
        if (availableRestaurants.length === 0) setLoading(false);
      })
      .catch((requestError: unknown) => {
        setError(
          requestError instanceof Error
            ? requestError.message
            : "Unable to load restaurants.",
        );
        setLoading(false);
      });
  }, []);

  const refreshOrders = useCallback(async () => {
    if (!restaurantId) return;
    try {
      const response = await apiRequest<DisplayResponse>(
        `/public/live-display/?restaurant_id=${restaurantId}`,
      );
      setOrders(response.orders);
      setRestaurantName(response.restaurant.name);
      setError("");
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "Unable to refresh order status.",
      );
    } finally {
      setLoading(false);
    }
  }, [restaurantId]);

  useEffect(() => {
    if (!restaurantId) {
      return;
    }

    const currentUrl = new URL(window.location.href);
    currentUrl.searchParams.set("restaurant_id", String(restaurantId));
    window.history.replaceState({}, "", currentUrl);
    const initialLoadTimer = window.setTimeout(() => {
      void refreshOrders();
    }, 0);

    const pollTimer = window.setInterval(() => {
      void refreshOrders();
    }, 15000);
    const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    let reconnectTimer: number | undefined;
    let reconnectAttempts = 0;
    let closedByEffect = false;
    let socket: WebSocket | undefined;

    const connect = () => {
      if (closedByEffect) return;
      setConnection((current) =>
        current === "connected" ? "reconnecting" : "connecting",
      );
      let currentSocket: WebSocket;
      try {
        currentSocket = new WebSocket(
          `${scheme}//${window.location.host}/ws/public/orders/?restaurant_id=${restaurantId}`,
        );
      } catch {
        setConnection("disconnected");
        reconnectTimer = window.setTimeout(connect, 3000);
        return;
      }
      socket = currentSocket;
      currentSocket.onopen = () => {
        reconnectAttempts = 0;
        setConnection("connected");
      };
      currentSocket.onmessage = (message) => {
        try {
          const event = JSON.parse(message.data) as {
            event: string;
            order?: DisplayOrder;
            public_number?: string;
          };
          if (event.event === "order.hidden" && event.public_number) {
            setOrders((current) =>
              current.filter((order) => order.public_number !== event.public_number),
            );
            return;
          }
          if (event.order && publicStatuses.includes(event.order.status)) {
            setOrders((current) => [
              event.order!,
              ...current.filter(
                (order) => order.public_number !== event.order?.public_number,
              ),
            ]);
          }
        } catch {
          setError("Received an invalid live order update. Polling remains active.");
        }
      };
      currentSocket.onclose = () => {
        if (closedByEffect) return;
        reconnectAttempts += 1;
        setConnection(reconnectAttempts >= 2 ? "polling" : "reconnecting");
        reconnectTimer = window.setTimeout(connect, 3000);
      };
      currentSocket.onerror = () => {
        setConnection("disconnected");
        currentSocket.close();
      };
    };

    connect();
    const clockTimer = window.setInterval(() => setNow(new Date()), 1000);
    return () => {
      closedByEffect = true;
      window.clearTimeout(initialLoadTimer);
      window.clearInterval(pollTimer);
      window.clearInterval(clockTimer);
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [restaurantId, refreshOrders]);

  const byStatus = (status: DisplayOrder["status"]) =>
    orders.filter((order) => order.status === status);
  const connectionLabel: Record<ConnectionState, string> = {
    connecting: "Connecting",
    connected: "Live updates connected",
    disconnected: "Live connection unavailable",
    reconnecting: "Reconnecting; automatic refresh is active",
    polling: "Automatic refresh active",
  };
  const statusLabels: Record<DisplayOrder["status"], string> = {
    CONFIRMED: "⏳ Confirmed",
    PREPARING: "🍳 Preparing in Kitchen",
    READY: "✅ Ready for Pickup",
  };
  const statusColors: Record<DisplayOrder["status"], string> = {
    CONFIRMED: "border-2 border-blue-300 bg-blue-50/90 shadow-md text-blue-950",
    PREPARING: "border-2 border-amber-400 bg-amber-50/90 shadow-lg text-amber-950",
    READY: "border-4 border-emerald-500 bg-emerald-50/95 shadow-2xl text-emerald-950 ring-4 ring-emerald-400/30",
  };

  return (
    <main className="min-h-screen bg-canteen-order p-4 text-slate-900 sm:p-8">
      <header className="flex flex-col justify-between gap-6 border-2 border-amber-300 bg-white/98 p-6 sm:p-8 rounded-3xl shadow-2xl backdrop-blur-xl xl:flex-row xl:items-center">
        <div className="flex-1">
          <div className="flex items-start gap-4">
            <Link
              to="/order"
              className="mt-1 flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-tr from-amber-500 to-orange-500 text-slate-950 font-black text-2xl hover:scale-105 transition shadow-lg flex-shrink-0"
              title="Return to Order Screen"
            >
              ←
            </Link>
            <div>
              {/* College & Counter Banner Badges */}
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="rounded-xl bg-gradient-to-r from-amber-500 to-orange-500 px-4 py-1.5 text-sm sm:text-base font-black uppercase tracking-wider text-slate-950 shadow-md">
                  RVCE CANTEEN
                </span>
                <span className="rounded-xl bg-amber-100 border-2 border-amber-300 px-3.5 py-1 text-sm sm:text-base font-black text-amber-950">
                  🔔 PICKUP COUNTER
                </span>
                <span className="text-xs sm:text-sm font-extrabold text-amber-800" aria-live="polite">
                  ● {connectionLabel[connection]}
                </span>
              </div>

              {/* HUGE, COMMANDING COLLEGE PICKUP COUNTER TITLE */}
              <h1 className="mt-3 text-3xl sm:text-5xl lg:text-6xl font-black text-slate-950 tracking-tight leading-tight">
                RV College of Engineering <span className="bg-gradient-to-r from-amber-600 via-orange-600 to-amber-700 bg-clip-text text-transparent">Pickup Counter</span>
              </h1>

              <div className="mt-2 flex flex-wrap items-center gap-2 text-lg sm:text-xl font-bold text-slate-600">
                <span>Live Order Tokens for:</span>
                <span className="rounded-lg bg-amber-50 border border-amber-300 px-3 py-0.5 font-black text-amber-900">
                  {restaurantName || "All Outlets"}
                </span>
              </div>

              <p className="mt-2 text-sm sm:text-base font-semibold text-slate-600">
                Watch your token number below. When it appears in{" "}
                <span className="rounded-lg bg-emerald-100 border border-emerald-300 px-2.5 py-0.5 font-black text-emerald-900">
                  Ready for Pickup
                </span>
                , collect it at the counter.
              </p>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 xl:flex-col xl:items-end">
          <div className="flex items-center gap-3">
            <label className="text-xs font-black uppercase tracking-wider text-slate-600" htmlFor="display-restaurant">
              Outlet:
            </label>
            <select
              id="display-restaurant"
              className="min-w-60 rounded-2xl border-2 border-slate-300 bg-white px-4 py-3 text-slate-900 font-bold outline-none focus:border-amber-500 focus:ring-2 focus:ring-amber-400/30 shadow-sm text-base"
              value={restaurantId ?? ""}
              onChange={(event) => {
                setLoading(true);
                setRestaurantId(event.target.value);
              }}
              disabled={!restaurants.length}
            >
              {restaurants.map((restaurant) => (
                <option value={restaurant.id} key={restaurant.id}>
                  {restaurant.name}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-xs font-black uppercase text-amber-800">Live Clock:</span>
            <p className="text-3xl sm:text-4xl font-mono font-black tabular-nums text-amber-600 bg-amber-50 px-5 py-2 rounded-2xl border-2 border-amber-300 shadow-md">
              {now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
            </p>
          </div>
        </div>
      </header>

      {error && (
        <div role="alert" className="mt-5 rounded-2xl border-2 border-rose-200 bg-rose-50 px-5 py-4 text-sm font-bold text-rose-800 shadow-md">
          {error}
        </div>
      )}

      {!restaurants.length && !loading && (
        <p className="mt-10 rounded-2xl border-2 border-slate-200 bg-white/95 p-8 text-center text-slate-600 font-bold shadow-md">
          No active restaurants are available for public order display.
        </p>
      )}

      {loading ? (
        <p className="py-16 text-center text-xl font-bold text-slate-600">Loading live order status…</p>
      ) : (
        <div className="mt-8 grid gap-6 lg:grid-cols-3">
          {publicStatuses.map((status) => {
            const statusOrders = byStatus(status);
            const statusBadgeStyles = {
              CONFIRMED: "bg-blue-100 text-blue-900 border-b border-blue-200",
              PREPARING: "bg-amber-100 text-amber-900 border-b border-amber-200",
              READY: "bg-emerald-100 text-emerald-950 border-b border-emerald-300",
            }[status];

            return (
              <section key={status} className="overflow-hidden rounded-3xl border-2 border-slate-200 bg-white/95 shadow-xl">
                <header className={`flex items-center justify-between px-6 py-4 ${statusBadgeStyles}`}>
                  <h2 className="text-xl font-extrabold sm:text-2xl">{statusLabels[status]}</h2>
                  <span className="rounded-xl bg-white px-3.5 py-1 text-lg font-black text-slate-900 shadow-sm border border-slate-200">
                    {statusOrders.length}
                  </span>
                </header>
                <div className="grid gap-3 p-5 sm:grid-cols-2 lg:grid-cols-1">
                  {statusOrders.map((order) => (
                    <article
                      key={order.public_number}
                      className={`rounded-2xl border p-5 text-center transition-all ${statusColors[status]}`}
                    >
                      <p className="text-xs font-black uppercase tracking-[0.2em] text-slate-500">
                        Order Token
                      </p>
                      <p className="mt-1 text-5xl sm:text-6xl font-black tracking-wider text-slate-950">
                        #{order.public_number}
                      </p>
                    </article>
                  ))}
                  {statusOrders.length === 0 && (
                    <p className="py-10 text-center font-semibold text-slate-400">
                      No orders in this status right now.
                    </p>
                  )}
                </div>
              </section>
            );
          })}
        </div>
      )}
      <footer className="mt-8 border-t border-slate-200 pt-4 text-center text-xs font-semibold text-slate-500">
        RV College of Engineering Canteen • Live token status board refreshes in real-time.
      </footer>
    </main>
  );
}
