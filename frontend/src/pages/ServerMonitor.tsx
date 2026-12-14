import { useCallback, useEffect, useState } from "react";
import { apiRequest } from "../api/apiClient";

type SystemStatus = {
  generated_at: string;
  server: {
    online: boolean;
    backend_healthy: boolean;
    app_version: string;
    device_id?: string;
    role?: string;
    debug: boolean;
  };
  database: {
    connected: boolean;
    engine: string;
    database?: string;
    latency_ms?: number;
    replica_set?: string | null;
    transactions?: boolean;
    error?: string;
  };
  mongodb: { enabled: boolean; connected: boolean | null; role: string; database?: string; latency_ms?: number; error?: string };
  redis: { connected: boolean; role: string; error?: string };
  network: {
    internet_connected: boolean;
    internet_checked_at: string | null;
    azure_configured: boolean;
    azure_endpoint_host: string | null;
    azure_status: string;
    azure_checked_at: string | null;
    last_azure_success_at: string | null;
    next_retry_at: string | null;
    last_error: string;
  };
  sync: {
    pending: number;
    processing: number;
    synced: number;
    failed: number;
    conflict: number;
    total: number;
    oldest_unsynced_at: string | null;
    last_acknowledged_at: string | null;
    last_ack_at: string | null;
    last_cycle_at: string | null;
    inbound_received: number;
    inbound_applied?: number;
    inbound_conflict?: number;
  };
  worker: { alive: boolean; worker_id: string; activity: string; started_at: string | null; heartbeat_at: string | null };
  device: {
    registered: boolean;
    device_id: string;
    name?: string;
    role?: string;
    device_type?: string;
    operating_system?: string;
    software_version?: string;
    connection_status?: string;
    registered_at?: string | null;
    last_active_at?: string | null;
    last_sync_at?: string | null;
    secret_configured?: boolean;
    secret_matches_registration?: boolean;
  };
  system: {
    cpu_percent: number;
    cpu_count: number;
    load_average: number[] | null;
    memory_percent: number;
    memory_used_mb: number;
    memory_total_mb: number;
    disk_percent: number;
    disk_free_gb: number;
    disk_total_gb: number;
    process_rss_mb: number;
    process_threads: number;
    process_pid: number;
    python_version: string;
    os_platform?: string;
    host_uptime_seconds: number;
    backend_uptime_seconds: number;
  };
  states: string[];
};

type SyncOperation = {
  operation_id: string;
  event_type: string;
  entity_type: string;
  entity_id: string;
  entity_version: number;
  status: string;
  retry_count: number;
  created_at: string;
  last_error: string;
};

const POLL_MS = 10000;

const STATE_STYLES: Record<string, string> = {
  "LOCAL SERVER ONLINE": "border-emerald-300 bg-emerald-50 text-emerald-900",
  "LOCAL CLIENT ONLINE": "border-emerald-300 bg-emerald-50 text-emerald-900",
  "SYNCHRONIZATION COMPLETED": "border-emerald-300 bg-emerald-50 text-emerald-900",
  "SYNCHRONIZATION IN PROGRESS": "border-sky-300 bg-sky-50 text-sky-900",
  "SYNCHRONIZATION PENDING": "border-amber-300 bg-amber-50 text-amber-900",
  "CLOUD SYNC NOT CONFIGURED": "border-slate-300 bg-slate-100 text-slate-700",
  "DATABASE NOT A REPLICA SET": "border-rose-300 bg-rose-50 text-rose-900",
};

function stateStyle(state: string) {
  return STATE_STYLES[state] ?? "border-rose-300 bg-rose-50 text-rose-900";
}

function formatTime(value: string | null | undefined) {
  if (!value) return "Never";
  return new Date(value).toLocaleString();
}

function formatDuration(seconds: number) {
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return [d && `${d}d`, (d || h) && `${h}h`, `${m}m`].filter(Boolean).join(" ");
}

function Dot({ ok }: { ok: boolean | null }) {
  const color = ok === null ? "bg-slate-300" : ok ? "bg-emerald-500" : "bg-rose-500";
  return <span className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ${color}`} />;
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <h3 className="mb-4 text-sm font-black uppercase tracking-wide text-slate-700">{title}</h3>
      <dl className="space-y-2.5 text-sm">{children}</dl>
    </section>
  );
}

function Row({ label, value, ok }: { label: string; value: React.ReactNode; ok?: boolean | null }) {
  return (
    <div className="flex items-start justify-between gap-4">
      <dt className="text-slate-500 font-medium">{label}</dt>
      <dd className="flex items-center gap-2 text-right font-bold text-slate-900 break-all">
        {ok !== undefined && <Dot ok={ok} />}
        {value}
      </dd>
    </div>
  );
}

function Meter({ label, percent, detail }: { label: string; percent: number; detail: string }) {
  const color = percent >= 90 ? "bg-rose-500" : percent >= 75 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <div>
      <div className="flex justify-between text-sm">
        <span className="font-medium text-slate-500">{label}</span>
        <span className="font-bold text-slate-900">{percent.toFixed(1)}%</span>
      </div>
      <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-100">
        <div className={`h-full rounded-full ${color}`} style={{ width: `${Math.min(percent, 100)}%` }} />
      </div>
      <p className="mt-1 text-xs text-slate-500">{detail}</p>
    </div>
  );
}

export default function ServerMonitor() {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [problemOps, setProblemOps] = useState<SyncOperation[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [lastFetched, setLastFetched] = useState<Date | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [data, failed, conflicts] = await Promise.all([
        apiRequest<SystemStatus>("/system/status/"),
        apiRequest<SyncOperation[]>("/sync/operations/?status=FAILED&limit=20"),
        apiRequest<SyncOperation[]>("/sync/operations/?status=CONFLICT&limit=20"),
      ]);
      setStatus(data);
      setProblemOps([...failed, ...conflicts]);
      setLastFetched(new Date());
      setError(null);
    } catch (requestError) {
      // The backend itself may be down: say so instead of showing stale "online".
      setError(requestError instanceof Error ? requestError.message : "Unable to reach the local backend.");
    }
  }, []);

  useEffect(() => {
    const first = window.setTimeout(() => void load(), 0);
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [load]);

  async function retryFailed() {
    setRetrying(true);
    setNotice(null);
    try {
      const result = await apiRequest<{ requeued: number }>("/sync/operations/retry/", {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNotice(`${result.requeued} operation(s) re-queued for synchronization.`);
      await load();
    } catch (requestError) {
      setNotice(requestError instanceof Error ? requestError.message : "Retry failed.");
    } finally {
      setRetrying(false);
    }
  }

  if (!status) {
    return (
      <section className="rounded-2xl border border-slate-200 bg-white p-8 text-sm shadow-sm">
        {error ? (
          <p role="alert" className="font-bold text-rose-700">
            LOCAL DEVICE UNREACHABLE: {error}
          </p>
        ) : (
          <p className="text-slate-500">Loading device status...</p>
        )}
      </section>
    );
  }

  const { network, sync, worker, device, system } = status;
  const effectiveRole = device.role ?? status.server.role ?? "SERVER";
  const isClient = effectiveRole === "CLIENT";

  return (
    <div className="space-y-6">
      {error && (
        <p role="alert" className="rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 text-sm font-bold text-rose-800">
          Lost contact with the local backend ({error}). Showing data from {lastFetched?.toLocaleTimeString()}.
        </p>
      )}

      <section className="flex flex-wrap items-center gap-2">
        {status.states.map((state) => (
          <span key={state} className={`rounded-full border-2 px-3 py-1 text-xs font-black tracking-wide ${stateStyle(state)}`}>
            {state}
          </span>
        ))}
        <span className="ml-auto text-xs font-medium text-slate-500">
          Updated {lastFetched?.toLocaleTimeString()} · refreshes every {POLL_MS / 1000}s
        </span>
      </section>

      <section className="grid grid-cols-2 gap-4 md:grid-cols-5">
        {[
          { label: "Pending", value: sync.pending, color: "text-amber-600" },
          { label: "Processing", value: sync.processing, color: "text-sky-600" },
          { label: "Synced", value: sync.synced, color: "text-emerald-600" },
          { label: "Failed", value: sync.failed, color: "text-rose-600" },
          { label: "Conflicts", value: sync.conflict, color: "text-rose-600" },
        ].map((tile) => (
          <div key={tile.label} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <p className="text-xs font-bold uppercase tracking-wide text-slate-500">{tile.label}</p>
            <p className={`mt-1 text-3xl font-black ${tile.color}`}>{tile.value}</p>
          </div>
        ))}
      </section>

      <div className="grid gap-6 lg:grid-cols-2 xl:grid-cols-3">
        <Card title={isClient ? "Client device" : "Server"}>
          <Row label="Local device" value="Online" ok={status.server.online} />
          <Row label="Backend health" value={status.server.backend_healthy ? "Healthy" : "Degraded"} ok={status.server.backend_healthy} />
          <Row
            label="MongoDB"
            value={status.database.connected ? `${status.database.database} · ${status.database.latency_ms} ms` : status.database.error ?? "Disconnected"}
            ok={status.database.connected}
          />
          <Row
            label="Transactions"
            value={status.database.transactions ? `Replica set ${status.database.replica_set}` : "Unavailable (not a replica set)"}
            ok={status.database.connected ? Boolean(status.database.transactions) : null}
          />
          <Row label="Redis (live orders)" value={status.redis.connected ? "Connected" : "Disconnected"} ok={status.redis.connected} />
          <Row label="Backend uptime" value={formatDuration(system.backend_uptime_seconds)} />
          <Row label="Host uptime" value={formatDuration(system.host_uptime_seconds)} />
        </Card>

        <Card title="Network & Cloud Sync">
          <Row label="Internet" value={network.internet_connected ? "Connected" : "Disconnected"} ok={network.internet_connected} />
          <Row
            label="Sync API (A1 private cloud)"
            value={network.azure_configured ? network.azure_status.replace("_", " ") : "Not configured"}
            ok={network.azure_configured ? network.azure_status === "CONNECTED" : null}
          />
          <Row label="Endpoint" value={network.azure_endpoint_host ?? "—"} />
          <Row label="Last sync success" value={formatTime(network.last_azure_success_at)} />
          <Row label="Last checked" value={formatTime(network.azure_checked_at)} />
          {network.next_retry_at && <Row label="Next retry" value={formatTime(network.next_retry_at)} />}
          {network.last_error && (
            <p className="rounded-lg bg-rose-50 px-3 py-2 text-xs font-medium text-rose-800 break-all">{network.last_error}</p>
          )}
        </Card>

        <Card title="Synchronization">
          <Row label="Sync worker" value={worker.alive ? worker.activity.replaceAll("_", " ") : "Not running"} ok={worker.alive} />
          <Row label="Worker heartbeat" value={formatTime(worker.heartbeat_at)} />
          <Row label="Last sync cycle" value={formatTime(sync.last_cycle_at)} />
          <Row label="Last acknowledgement" value={formatTime(sync.last_ack_at ?? sync.last_acknowledged_at)} />
          <Row label="Oldest unsynced" value={formatTime(sync.oldest_unsynced_at)} />
          <Row label="Total operations" value={sync.total} />
          <Row label="Inbound awaiting apply" value={sync.inbound_received} />
          <Row label="Inbound applied" value={sync.inbound_applied ?? 0} />
          <Row label="Inbound conflicts" value={sync.inbound_conflict ?? 0} />
        </Card>

        <Card title="Device">
          <Row label="Device ID" value={device.device_id} ok={device.registered} />
          <Row label="Role" value={device.registered ? `${effectiveRole} · ${device.device_type}` : effectiveRole} />
          <Row label="Operating system" value={device.operating_system ?? system.os_platform ?? "Unknown"} />
          {device.registered ? (
            <>
              <Row label="Name" value={device.name} />
              <Row label="App version" value={device.software_version} />
              <Row label="Connection" value={device.connection_status} />
              <Row
                label="Device credentials"
                value={!device.secret_configured ? "Missing" : device.secret_matches_registration ? "Configured" : "Changed since registration"}
                ok={device.secret_configured && device.secret_matches_registration}
              />
              <Row label="Last synced" value={formatTime(device.last_sync_at)} />
            </>
          ) : (
            <p className="text-xs font-medium text-amber-800">Not registered. Run: python manage.py register_device</p>
          )}
        </Card>

        <Card title="System resources">
          <Meter label="CPU" percent={system.cpu_percent} detail={`${system.cpu_count} cores · load ${system.load_average?.join(" / ") ?? "n/a"}`} />
          <Meter label="Memory" percent={system.memory_percent} detail={`${system.memory_used_mb} / ${system.memory_total_mb} MB`} />
          <Meter label="Disk" percent={system.disk_percent} detail={`${system.disk_free_gb} GB free of ${system.disk_total_gb} GB`} />
        </Card>

        <Card title="Backend process">
          <Row label="PID" value={system.process_pid} />
          <Row label="Memory (RSS)" value={`${system.process_rss_mb} MB`} />
          <Row label="Threads" value={system.process_threads} />
          <Row label="Python" value={system.python_version} />
          <Row label="Debug mode" value={status.server.debug ? "On" : "Off"} ok={!status.server.debug} />
        </Card>
      </div>

      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-black uppercase tracking-wide text-slate-700">
            Failed & conflicting operations
          </h3>
          <button
            type="button"
            disabled={retrying || problemOps.length === 0}
            onClick={() => void retryFailed()}
            className="rounded-xl bg-gradient-to-r from-amber-500 to-orange-500 px-4 py-2 text-xs font-black text-white shadow-md disabled:opacity-40"
          >
            {retrying ? "Re-queuing..." : "Retry all"}
          </button>
        </div>
        {notice && <p className="mt-3 text-xs font-bold text-slate-700">{notice}</p>}
        {problemOps.length === 0 ? (
          <p className="mt-3 text-sm text-slate-500">No failed or conflicting operations.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="py-2 pr-4">Event</th>
                  <th className="py-2 pr-4">Entity</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 pr-4">Retries</th>
                  <th className="py-2 pr-4">Created</th>
                  <th className="py-2">Last error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {problemOps.map((op) => (
                  <tr key={op.operation_id}>
                    <td className="py-2 pr-4 font-bold text-slate-900">{op.event_type}</td>
                    <td className="py-2 pr-4">{op.entity_type} #{op.entity_id} v{op.entity_version}</td>
                    <td className="py-2 pr-4 font-bold text-rose-700">{op.status}</td>
                    <td className="py-2 pr-4">{op.retry_count}</td>
                    <td className="py-2 pr-4">{formatTime(op.created_at)}</td>
                    <td className="py-2 text-slate-600 break-all">{op.last_error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
