import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { apiRequest } from "../api/apiClient";

type AccountFormProps = { title: string; description: string };

function AccountFrame({ title, description, children }: AccountFormProps & { children: ReactNode }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canteen-login p-4 text-slate-900">
      <section className="w-full max-w-lg space-y-6 rounded-3xl border-2 border-amber-200/80 bg-white p-7 shadow-2xl sm:p-10">
        <header>
          <div className="flex items-center justify-between mb-4">
            <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-tr from-amber-500 to-orange-500 text-2xl font-black text-white shadow-md">
              Q
            </span>
            <Link to="/admin/login" className="text-xs font-bold text-amber-700 hover:text-amber-800 hover:underline">
              ← Back to Sign In
            </Link>
          </div>
          <p className="text-xs font-black uppercase tracking-widest text-amber-600">
            RV College of Engineering Canteen
          </p>
          <h1 className="mt-1 text-2xl font-black text-slate-900 sm:text-3xl">{title}</h1>
          <p className="mt-2 text-sm text-slate-600 font-medium">{description}</p>
        </header>
        {children}
      </section>
    </main>
  );
}

function AccountMessages({ error, success }: { error: string; success: string }) {
  return (
    <>
      {error && (
        <p role="alert" className="rounded-2xl border-2 border-rose-300 bg-rose-50 px-4 py-3.5 text-sm font-bold text-rose-800 shadow-sm">
          {error}
        </p>
      )}
      {success && (
        <p role="status" className="rounded-2xl border-2 border-emerald-300 bg-emerald-50 px-4 py-3.5 text-sm font-bold text-emerald-800 shadow-sm">
          {success}
        </p>
      )}
    </>
  );
}

const inputStyles =
  "mt-2 block w-full rounded-2xl border-2 border-slate-300 bg-white px-4 py-3.5 text-base font-bold text-slate-900 placeholder:text-slate-400 outline-none transition focus:border-amber-500 focus:ring-4 focus:ring-amber-500/20";

const buttonStyles =
  "w-full rounded-2xl bg-gradient-to-r from-amber-500 via-amber-400 to-orange-500 py-4 text-lg font-black text-white shadow-xl shadow-amber-500/25 transition hover:brightness-105 active:scale-95 disabled:cursor-not-allowed disabled:opacity-60";

export function InitialSetupPage() {
  const [available, setAvailable] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    void apiRequest<{ available: boolean }>("/auth/setup/")
      .then((result) => {
        if (active) setAvailable(result.available);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to check setup status.");
      });
    return () => {
      active = false;
    };
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(event.currentTarget);
    try {
      await apiRequest("/auth/setup/", {
        method: "POST",
        body: JSON.stringify(Object.fromEntries(form.entries())),
      });
      window.location.assign("/admin");
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to complete setup.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AccountFrame
      title="Create your owner account"
      description="Sign up as a restaurant owner and create a restaurant workspace. Each owner account manages its own restaurant."
    >
      <AccountMessages error={error} success="" />
      {available === false ? (
        <div className="space-y-4">
          <div className="rounded-2xl border-2 border-amber-300 bg-amber-50 p-5 text-sm font-bold text-amber-900 shadow-sm">
            <span className="text-xl mr-2">✓</span>
            Initial setup is completed. Please sign in with your staff account.
          </div>
          <Link
            className="inline-block w-full text-center rounded-2xl bg-gradient-to-r from-amber-500 to-orange-500 px-6 py-4 text-base font-black text-white shadow-lg hover:brightness-105"
            to="/admin/login"
          >
            Go to staff sign in →
          </Link>
        </div>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          {[
            ["username", "Username", "text"],
            ["email", "Email", "email"],
            ["restaurant_name", "Restaurant name", "text"],
            ["phone_number", "Phone number", "tel"],
            ["address", "Restaurant address", "text"],
            ["password", "Password", "password"],
            ["password_confirm", "Confirm password", "password"],
          ].map(([name, label, type]) => (
            <label key={name} className="block text-sm font-bold text-slate-800">
              {label}
              {name === "address" ? (
                <textarea
                  name={name}
                  required
                  rows={2}
                  className={inputStyles}
                />
              ) : (
                <input
                  name={name}
                  type={type}
                  required={name !== "phone_number"}
                  maxLength={name === "phone_number" ? 10 : undefined}
                  autoComplete={name.includes("password") ? "new-password" : undefined}
                  className={inputStyles}
                />
              )}
            </label>
          ))}
          <button type="submit" disabled={busy || available === null} className={buttonStyles}>
            {busy ? "Creating account…" : "Create owner account →"}
          </button>
        </form>
      )}
    </AccountFrame>
  );
}

export function InvitationAcceptPage() {
  const { token = "" } = useParams();
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(event.currentTarget);
    try {
      const result = await apiRequest<{ detail: string }>("/auth/invitations/accept/", {
        method: "POST",
        body: JSON.stringify({
          token,
          password: form.get("password"),
          password_confirm: form.get("password_confirm"),
        }),
      });
      setSuccess(result.detail);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to accept invitation.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AccountFrame
      title="Set your staff password"
      description="Choose a password to activate your restaurant account. Invitation links are single-use and expire after 24 hours."
    >
      <AccountMessages error={error} success={success} />
      {!success && (
        <form onSubmit={submit} className="space-y-4">
          <label className="block text-sm font-bold text-slate-800">
            New password
            <input
              name="password"
              type="password"
              required
              autoComplete="new-password"
              className={inputStyles}
            />
          </label>
          <label className="block text-sm font-bold text-slate-800">
            Confirm password
            <input
              name="password_confirm"
              type="password"
              required
              autoComplete="new-password"
              className={inputStyles}
            />
          </label>
          <button type="submit" disabled={busy} className={buttonStyles}>
            {busy ? "Activating…" : "Set password →"}
          </button>
        </form>
      )}
      {success && (
        <Link to="/admin/login" className="inline-block text-sm font-black text-amber-700 hover:underline">
          ← Go to sign in
        </Link>
      )}
    </AccountFrame>
  );
}

export function PasswordResetRequestPage() {
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(event.currentTarget);
    try {
      const result = await apiRequest<{ detail: string }>("/auth/password/reset/", {
        method: "POST",
        body: JSON.stringify({ email: form.get("email") }),
      });
      setSuccess(result.detail);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to request a password reset.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AccountFrame
      title="Reset your password"
      description="Enter your account email. If it matches an active account, reset instructions will be sent."
    >
      <AccountMessages error={error} success={success} />
      <form onSubmit={submit} className="space-y-4">
        <label className="block text-sm font-bold text-slate-800">
          Email address
          <input
            name="email"
            type="email"
            required
            autoComplete="email"
            placeholder="staff@rvce.edu.in"
            className={inputStyles}
          />
        </label>
        <button type="submit" disabled={busy} className={buttonStyles}>
          {busy ? "Sending…" : "Send reset instructions →"}
        </button>
      </form>
      <div className="pt-2 text-center">
        <Link to="/admin/login" className="text-sm font-bold text-amber-700 hover:underline">
          ← Back to sign in
        </Link>
      </div>
    </AccountFrame>
  );
}

export function PasswordResetConfirmPage() {
  const [searchParams] = useSearchParams();
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(event.currentTarget);
    try {
      const result = await apiRequest<{ detail: string }>("/auth/password/reset/confirm/", {
        method: "POST",
        body: JSON.stringify({
          uid: searchParams.get("uid"),
          token: searchParams.get("token"),
          password: form.get("password"),
          password_confirm: form.get("password_confirm"),
        }),
      });
      setSuccess(result.detail);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to reset the password.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AccountFrame
      title="Choose a new password"
      description="Reset links expire and can be used only once."
    >
      <AccountMessages error={error} success={success} />
      {!success && (
        <form onSubmit={submit} className="space-y-4">
          <label className="block text-sm font-bold text-slate-800">
            New password
            <input
              name="password"
              type="password"
              required
              autoComplete="new-password"
              className={inputStyles}
            />
          </label>
          <label className="block text-sm font-bold text-slate-800">
            Confirm password
            <input
              name="password_confirm"
              type="password"
              required
              autoComplete="new-password"
              className={inputStyles}
            />
          </label>
          <button type="submit" disabled={busy} className={buttonStyles}>
            {busy ? "Resetting…" : "Reset password →"}
          </button>
        </form>
      )}
      {success && (
        <Link to="/admin/login" className="inline-block text-sm font-black text-amber-700 hover:underline">
          ← Go to sign in
        </Link>
      )}
    </AccountFrame>
  );
}

export function PasswordChangePage() {
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const formElement = event.currentTarget;
    const form = new FormData(event.currentTarget);
    try {
      const result = await apiRequest<{ detail: string }>("/auth/password/change/", {
        method: "POST",
        body: JSON.stringify({
          current_password: form.get("current_password"),
          password: form.get("password"),
          password_confirm: form.get("password_confirm"),
        }),
      });
      setSuccess(result.detail);
      formElement.reset();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to change password.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <header className="relative overflow-hidden rounded-3xl border-2 border-amber-200 bg-white p-6 shadow-xl sm:p-8">
        <p className="text-xs font-black uppercase tracking-widest text-amber-600">Account Security</p>
        <h1 className="mt-2 text-3xl font-black text-slate-900 sm:text-4xl">Change Password</h1>
        <p className="mt-1 text-sm text-slate-600 font-medium">Update your staff account credentials.</p>
      </header>
      <AccountMessages error={error} success={success} />
      <form onSubmit={submit} className="space-y-4 rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-xl sm:p-8">
        {[
          ["current_password", "Current password", "current-password"],
          ["password", "New password", "new-password"],
          ["password_confirm", "Confirm new password", "new-password"],
        ].map(([name, label, autocomplete]) => (
          <label key={name} className="block text-sm font-bold text-slate-800">
            {label}
            <input
              name={name}
              type="password"
              required
              autoComplete={autocomplete}
              className={inputStyles}
            />
          </label>
        ))}
        <button type="submit" disabled={busy} className={buttonStyles}>
          {busy ? "Saving…" : "Update password →"}
        </button>
      </form>
    </div>
  );
}
