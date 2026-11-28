import { Link } from "react-router-dom";

export default function CustomerEntry() {
  return (
    <main className="relative isolate flex min-h-screen items-center justify-center overflow-x-hidden bg-canteen-home px-4 py-8 text-slate-900 sm:px-8 lg:py-16">
      {/* Ambient background glow & radial gradient */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 -z-10 bg-[radial-gradient(ellipse_at_50%_0%,rgba(245,158,11,0.2),transparent_65%),radial-gradient(ellipse_at_80%_80%,rgba(16,185,129,0.15),transparent_60%)]"
      />

      <div className="mx-auto w-full max-w-6xl">
        {/* Brand & Kiosk Welcome Header - High Visibility from 10ft */}
        <header className="mb-10 rounded-3xl border-2 border-amber-300/80 bg-white/95 p-8 shadow-2xl backdrop-blur-xl text-center">
          <div className="inline-flex items-center gap-3 rounded-full border-2 border-amber-300 bg-amber-50 px-6 py-2 shadow-sm">
            <span className="flex h-9 w-9 items-center justify-center rounded-full bg-gradient-to-tr from-amber-500 to-orange-500 text-lg font-black text-white shadow-md">
              Q
            </span>
            <span className="text-sm font-extrabold uppercase tracking-[0.2em] text-amber-900">
              RV College of Engineering Canteen • Touch Kiosk
            </span>
          </div>

          <h1 className="mt-4 text-4xl font-black tracking-tight text-slate-950 sm:text-6xl lg:text-7xl">
            Welcome to <span className="bg-gradient-to-r from-amber-600 via-orange-600 to-amber-700 bg-clip-text text-transparent">RVCE Canteen</span>
          </h1>
          <p className="mx-auto mt-3 max-w-2xl text-xl font-bold text-slate-700 sm:text-2xl">
            Vote for tomorrow's special dishes, order your favorites, and track counter tokens live.
          </p>
        </header>

        {/* 10-Foot Distance Optimized Action Cards - Featuring Tomorrow's Menu Voting as Primary */}
        <section aria-label="Kiosk customer options" className="grid gap-6 sm:grid-cols-2 lg:grid-cols-2">
          {/* FLAGSHIP HERO 1: Tomorrow's Menu Voting (Like / Dislike) */}
          <Link
            to="/menu-voting"
            aria-label="Vote Like or Dislike for Tomorrow's Menu"
            className="group relative flex min-h-80 cursor-pointer flex-col justify-between overflow-hidden rounded-3xl border-2 border-emerald-400 bg-white/95 p-8 shadow-2xl backdrop-blur-xl transition-all duration-300 hover:-translate-y-2 hover:border-emerald-500 hover:shadow-emerald-200/50 focus-visible:outline focus-visible:outline-4 focus-visible:outline-emerald-500"
          >
            <div className="absolute -right-8 -top-8 h-44 w-44 rounded-full bg-emerald-100/60 blur-3xl transition-all group-hover:bg-emerald-200/60" />

            <div className="flex items-center justify-between">
              <span className="flex h-16 w-16 items-center justify-center rounded-2xl bg-gradient-to-tr from-emerald-500 to-teal-500 text-3xl font-black text-white shadow-lg shadow-emerald-500/30">
                🗳️
              </span>
              <span className="rounded-full border-2 border-emerald-300 bg-emerald-50 px-4 py-1.5 text-xs font-black uppercase tracking-wider text-emerald-800 animate-pulse">
                ★ Core Kiosk Theme
              </span>
            </div>

            <div className="mt-8">
              <div className="flex items-center gap-2">
                <span className="text-2xl">👍</span>
                <span className="text-2xl">👎</span>
                <h2 className="text-3xl font-black text-slate-900 sm:text-4xl">
                  Tomorrow's Menu Poll
                </h2>
              </div>
              <p className="mt-2 text-lg font-medium text-slate-600">
                Vote <strong className="text-emerald-700">Like 👍</strong> or <strong className="text-rose-600">Dislike 👎</strong> on candidate dishes. The canteen prepares what students vote for!
              </p>
              <div className="mt-6 flex items-center gap-3 text-lg font-bold text-emerald-700 transition-all group-hover:translate-x-2">
                <span>Cast Your Vote for Tomorrow</span>
                <span className="text-2xl">→</span>
              </div>
            </div>
          </Link>

          {/* FLAGSHIP HERO 2: Order Food Now */}
          <Link
            to="/order"
            aria-label="Start ordering food"
            className="group relative flex min-h-80 cursor-pointer flex-col justify-between overflow-hidden rounded-3xl border-2 border-amber-400 bg-white/95 p-8 shadow-2xl backdrop-blur-xl transition-all duration-300 hover:-translate-y-2 hover:border-amber-500 hover:shadow-amber-200/50 focus-visible:outline focus-visible:outline-4 focus-visible:outline-amber-500"
          >
            <div className="absolute -right-8 -top-8 h-44 w-44 rounded-full bg-amber-100/60 blur-3xl transition-all group-hover:bg-amber-200/60" />

            <div className="flex items-center justify-between">
              <span className="flex h-16 w-16 items-center justify-center rounded-2xl bg-gradient-to-tr from-amber-500 to-orange-500 text-3xl font-black text-white shadow-lg shadow-amber-500/30">
                🍽️
              </span>
              <span className="rounded-full border-2 border-amber-300 bg-amber-50 px-4 py-1.5 text-xs font-black uppercase tracking-wider text-amber-800">
                Today's Menu
              </span>
            </div>

            <div className="mt-8">
              <h2 className="text-3xl font-black text-slate-900 sm:text-4xl">
                Order Food Now
              </h2>
              <p className="mt-2 text-lg font-medium text-slate-600">
                Touch to browse today's menu, use voice search 🎤, and checkout with UPI QR.
              </p>
              <div className="mt-6 flex items-center gap-3 text-lg font-bold text-amber-700 transition-all group-hover:translate-x-2">
                <span>Explore Menu & Order</span>
                <span className="text-2xl">→</span>
              </div>
            </div>
          </Link>

          {/* SECONDARY CARD 1: Live Order Token Display */}
          <Link
            to="/live-display"
            aria-label="View live order tokens status"
            className="group relative flex min-h-64 cursor-pointer flex-col justify-between rounded-3xl border-2 border-sky-200 bg-white/95 p-8 shadow-xl backdrop-blur-xl transition-all duration-300 hover:-translate-y-2 hover:border-sky-400 hover:shadow-sky-100 focus-visible:outline focus-visible:outline-4 focus-visible:outline-sky-400"
          >
            <div className="flex items-center justify-between">
              <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-sky-50 text-2xl font-bold text-sky-600 border border-sky-200">
                📟
              </span>
              <span className="flex h-3 w-3 rounded-full bg-sky-500 animate-pulse" />
            </div>

            <div className="mt-6">
              <h2 className="text-2xl font-black text-slate-900">
                Live Token Display
              </h2>
              <p className="mt-2 text-base text-slate-600 font-medium">
                Check whether your counter token is preparing or ready for pickup.
              </p>
              <div className="mt-4 flex items-center gap-2 text-base font-bold text-sky-700 transition group-hover:translate-x-1">
                <span>View Status</span>
                <span>→</span>
              </div>
            </div>
          </Link>

          {/* SECONDARY CARD 2: Rate Your Food & Feedback */}
          <Link
            to="/food-ratings"
            aria-label="Rate your food and leave feedback"
            className="group relative flex min-h-64 cursor-pointer flex-col justify-between rounded-3xl border-2 border-amber-200 bg-white/95 p-8 shadow-xl backdrop-blur-xl transition-all duration-300 hover:-translate-y-2 hover:border-amber-400 hover:shadow-amber-100 focus-visible:outline focus-visible:outline-4 focus-visible:outline-amber-400"
          >
            <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-amber-50 text-2xl font-bold text-amber-600 border border-amber-200">
              ⭐
            </span>

            <div className="mt-6">
              <h2 className="text-2xl font-black text-slate-900">
                Rate Food & Feedback
              </h2>
              <p className="mt-2 text-base text-slate-600 font-medium">
                Already collected your order? Share your rating and tell us how the food tasted!
              </p>
              <div className="mt-4 flex items-center gap-2 text-base font-bold text-amber-700 transition group-hover:translate-x-1">
                <span>Leave Feedback</span>
                <span>→</span>
              </div>
            </div>
          </Link>
        </section>

        {/* Footer: Admin Management Link */}
        <footer className="mt-10 flex flex-wrap items-center justify-between gap-4 rounded-2xl border-2 border-slate-200 bg-white/90 px-6 py-4 shadow-md backdrop-blur-md">
          <p className="text-sm font-bold text-slate-700">
            RV College of Engineering Canteen Automation • Mysore Road, Bengaluru
          </p>

          <div className="flex items-center gap-3 text-sm">
            <span className="text-slate-500 font-semibold">Staff / Counter Management:</span>
            <Link
              to="/admin/login"
              className="rounded-xl border-2 border-amber-300 bg-amber-50 px-4 py-2 font-black text-amber-800 shadow-sm transition hover:bg-amber-100 hover:text-amber-900"
            >
              Admin Sign In →
            </Link>
          </div>
        </footer>
      </div>
    </main>
  );
}
