import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { apiRequest } from "../api/apiClient";
import {
  chooseRestaurantId,
  storeSelectedRestaurantId,
} from "../api/restaurantSelection";

type VotingRestaurant = {
  id: string;
  name: string;
  is_active?: boolean;
};

type AdminVotingOption = {
  id: string;
  name: string;
  category: string;
  description: string;
  price: string | number;
  image_url: string | null;
  eligible: boolean;
  votes: number;
  likes: number;
  dislikes: number;
};

type AdminVotingPoll = {
  restaurant: VotingRestaurant;
  vote_date: string;
  is_open: boolean;
  starts_at: string;
  ends_at: string;
  publish_results: boolean;
  use_all_active_items: boolean;
  total_votes: number;
  abstentions: number;
  options: AdminVotingOption[];
};

function mapAdminOptions(options: AdminVotingOption[]): CandidateDish[] {
  return options.map((option) => ({
    id: option.id,
    name: option.name,
    category: option.category,
    description: option.description,
    price: Number(option.price),
    imageUrl: option.image_url || "/images/menu-placeholder.svg",
    likes: option.likes,
    dislikes: option.dislikes,
    approvedForTomorrow: option.eligible,
  }));
}

export type CandidateDish = {
  id: string;
  name: string;
  category: string;
  description: string;
  price: number;
  imageUrl: string;
  likes: number;
  dislikes: number;
  approvedForTomorrow: boolean;
};

// Seed candidate dishes for Tomorrow's Menu Poll at RV College of Engineering
export const defaultCandidateDishes: CandidateDish[] = [
  {
    id: "seed-1",
    name: "Crispy Masala Dosa",
    category: "South Indian Breakfast",
    description: "Golden crispy rice crepe smeared with red chutney and spiced potato masala, served with coconut chutney & sambar.",
    price: 60,
    imageUrl: "/images/masala_dosa.jpg",
    likes: 142,
    dislikes: 8,
    approvedForTomorrow: true,
  },
  {
    id: "seed-2",
    name: "Karnataka Bisi Bele Bath",
    category: "Lunch Specials",
    description: "Traditional hot lentil rice cooked with garden vegetables, tamarind, and aromatic spices with boondi topping.",
    price: 65,
    imageUrl: "/images/bisi_bele_bath.jpg",
    likes: 118,
    dislikes: 12,
    approvedForTomorrow: true,
  },
  {
    id: "seed-3",
    name: "Crispy Mysore Bhajji (4 pcs)",
    category: "Evening Snacks",
    description: "Deep-fried golden flour dumplings, fluffy inside and crispy outside, served with spicy coconut chutney.",
    price: 40,
    imageUrl: "/images/mysore_bhajji.jpg",
    likes: 95,
    dislikes: 14,
    approvedForTomorrow: true,
  },
  {
    id: "seed-4",
    name: "Special Pani Puri (6 pcs)",
    category: "Chaat Counter",
    description: "Crispy puffed puris loaded with spiced chickpea-potato mash, dunked in zesty mint water and sweet tamarind sauce.",
    price: 45,
    imageUrl: "/images/panipuri.jpg",
    likes: 164,
    dislikes: 6,
    approvedForTomorrow: true,
  },
  {
    id: "seed-5",
    name: "Refreshing Curd Rice",
    category: "Lunch Specials",
    description: "Cooling seasoned curd rice tempered with mustard seeds, curry leaves, pomegranate pearls, and green chilies.",
    price: 50,
    imageUrl: "/images/curd_rice.jpg",
    likes: 72,
    dislikes: 19,
    approvedForTomorrow: false,
  },
  {
    id: "seed-6",
    name: "Button Idli Vada Combo",
    category: "South Indian Breakfast",
    description: "Steamed fluffy rice cakes and crunchy medu vada served piping hot with home-style Karnataka sambar.",
    price: 55,
    imageUrl: "/images/idli.jpg",
    likes: 130,
    dislikes: 7,
    approvedForTomorrow: true,
  },
  {
    id: "seed-7",
    name: "Malabar Parotta with Kurma",
    category: "Lunch Specials",
    description: "Flaky layered flatbread served with rich mixed vegetable coconut kurma.",
    price: 70,
    imageUrl: "/images/parotta.jpg",
    likes: 156,
    dislikes: 11,
    approvedForTomorrow: true,
  },
  {
    id: "seed-8",
    name: "Chow Chow Bath",
    category: "South Indian Breakfast",
    description: "Popular Bangalore duo of savory spicy Kharabath and sweet Kesari bath with cashew nuts.",
    price: 60,
    imageUrl: "/images/chow_chow_bath.jpg",
    likes: 88,
    dislikes: 15,
    approvedForTomorrow: false,
  },
  {
    id: "seed-9",
    name: "Crispy Gobi Manchurian",
    category: "Evening Snacks",
    description: "Crispy fried cauliflower florets tossed in tangy soya-garlic-chilli sauce with spring onions.",
    price: 75,
    imageUrl: "/images/gobi.jpg",
    likes: 175,
    dislikes: 9,
    approvedForTomorrow: true,
  },
  {
    id: "seed-10",
    name: "Ice Cream with Chocolate Fudge",
    category: "Desserts & Shakes",
    description: "Creamy vanilla scoop drizzled with hot rich chocolate fudge sauce and crunchy nuts.",
    price: 50,
    imageUrl: "/images/Ice_cream_with_chocolate_syrup.jpg",
    likes: 189,
    dislikes: 5,
    approvedForTomorrow: true,
  },
];

type MenuVotingProps = {
  management?: boolean;
};

export default function MenuVoting({ management = false }: MenuVotingProps) {
  const [dishes, setDishes] = useState<CandidateDish[]>(() => {
    if (management) return [];
    const saved = localStorage.getItem("rvce_tomorrow_menu_votes");
    if (saved) {
      try {
        return JSON.parse(saved);
      } catch {
        return defaultCandidateDishes;
      }
    }
    return defaultCandidateDishes;
  });

  const [userVotes, setUserVotes] = useState<Record<string, "LIKE" | "DISLIKE">>(() => {
    const saved = localStorage.getItem("rvce_user_voted_map");
    if (saved) {
      try {
        return JSON.parse(saved);
      } catch {
        return {};
      }
    }
    return {};
  });

  const [activeCategory, setActiveCategory] = useState("All");
  const [search, setSearch] = useState("");
  const [saveNotice, setSaveNotice] = useState("");
  const [restaurants, setRestaurants] = useState<VotingRestaurant[]>([]);
  const [restaurantId, setRestaurantId] = useState<string | null>(null);
  const [adminPoll, setAdminPoll] = useState<AdminVotingPoll | null>(null);
  const [adminLoading, setAdminLoading] = useState(management);
  const [adminError, setAdminError] = useState("");
  const [savingConfiguration, setSavingConfiguration] = useState(false);

  useEffect(() => {
    if (management) return;
    localStorage.setItem("rvce_tomorrow_menu_votes", JSON.stringify(dishes));
  }, [dishes, management]);

  useEffect(() => {
    if (management) return;
    localStorage.setItem("rvce_user_voted_map", JSON.stringify(userVotes));
  }, [userVotes, management]);

  useEffect(() => {
    if (!management) return;

    let active = true;
    void apiRequest<VotingRestaurant[]>("/restaurants/?include_inactive=true")
      .then((data) => {
        if (!active) return;
        const selectableRestaurants = data.filter(
          (restaurant) => restaurant.is_active !== false,
        );
        setRestaurants(selectableRestaurants);
        const preferredId =
          chooseRestaurantId(selectableRestaurants) ??
          selectableRestaurants[0]?.id ??
          null;
        setRestaurantId((currentId) =>
          currentId &&
          selectableRestaurants.some(
            (restaurant) => restaurant.id === currentId,
          )
            ? currentId
            : preferredId,
        );
        if (preferredId !== null) storeSelectedRestaurantId(preferredId);
        if (selectableRestaurants.length === 0) setAdminLoading(false);
      })
      .catch((requestError: unknown) => {
        if (!active) return;
        setAdminError(
          requestError instanceof Error
            ? requestError.message
            : "Unable to load restaurant access.",
        );
        setAdminLoading(false);
      });

    return () => {
      active = false;
    };
  }, [management]);

  useEffect(() => {
    if (!management || restaurantId === null) return;

    let active = true;

    void apiRequest<AdminVotingPoll>(
      `/menu-votes/?restaurant_id=${restaurantId}&manage=true`,
    )
      .then((poll) => {
        if (!active) return;
        setAdminPoll(poll);
        setDishes(mapAdminOptions(poll.options));
        setActiveCategory("All");
      })
      .catch((requestError: unknown) => {
        if (!active) return;
        setAdminError(
          requestError instanceof Error
            ? requestError.message
            : "Unable to load this restaurant's voting menu.",
        );
      })
      .finally(() => {
        if (active) setAdminLoading(false);
      });

    return () => {
      active = false;
    };
  }, [management, restaurantId]);

  const categories = useMemo(() => {
    const set = new Set(dishes.map((d) => d.category));
    return ["All", ...Array.from(set)];
  }, [dishes]);

  const filteredDishes = useMemo(() => {
    return dishes.filter((dish) => {
      const matchCat = activeCategory === "All" || dish.category === activeCategory;
      const matchSearch =
        search.trim() === "" ||
        dish.name.toLowerCase().includes(search.toLowerCase()) ||
        dish.category.toLowerCase().includes(search.toLowerCase());
      return matchCat && matchSearch;
    });
  }, [dishes, activeCategory, search]);

  // Student voting handler
  const handleVote = (dishId: string, sentiment: "LIKE" | "DISLIKE") => {
    const previousVote = userVotes[dishId];

    setDishes((prev) =>
      prev.map((dish) => {
        if (dish.id !== dishId) return dish;

        let newLikes = dish.likes;
        let newDislikes = dish.dislikes;

        if (previousVote === "LIKE") newLikes = Math.max(0, newLikes - 1);
        if (previousVote === "DISLIKE") newDislikes = Math.max(0, newDislikes - 1);

        if (previousVote !== sentiment) {
          if (sentiment === "LIKE") newLikes += 1;
          if (sentiment === "DISLIKE") newDislikes += 1;
        }

        return { ...dish, likes: newLikes, dislikes: newDislikes };
      }),
    );

    setUserVotes((prev) => {
      const copy = { ...prev };
      if (previousVote === sentiment) {
        delete copy[dishId];
      } else {
        copy[dishId] = sentiment;
      }
      return copy;
    });

    // Also attempt background sync to API if available
    void apiRequest("/menu-voting/", {
      method: "POST",
      body: JSON.stringify({
        menu_item_id: dishId,
        sentiment: sentiment,
        abstain: false,
      }),
    }).catch(() => {
      // Graceful fallback to client state if endpoint unavailable
    });
  };

  // Admin toggle "Approved for tomorrow"
  const toggleTomorrowApproval = (dishId: string) => {
    setDishes((prev) =>
      prev.map((d) =>
        d.id === dishId ? { ...d, approvedForTomorrow: !d.approvedForTomorrow } : d,
      ),
    );
  };

  const handlePublishMenu = async () => {
    if (restaurantId === null) return;

    const approved = dishes.filter((d) => d.approvedForTomorrow);
    setSavingConfiguration(true);
    setAdminError("");
    setSaveNotice("");
    try {
      const path = `/menu-votes/?restaurant_id=${restaurantId}&manage=true`;
      await apiRequest(path, {
        method: "PATCH",
        body: JSON.stringify({
          eligible_menu_item_ids: approved.map((dish) => dish.id),
        }),
      });
      const updatedPoll = await apiRequest<AdminVotingPoll>(path);
      setAdminPoll(updatedPoll);
      setDishes(mapAdminOptions(updatedPoll.options));
      setSaveNotice(
        `Voting options saved for ${updatedPoll.restaurant.name} (${approved.length} dishes selected).`,
      );
    } catch (requestError) {
      setAdminError(
        requestError instanceof Error
          ? requestError.message
          : "Unable to save the restaurant's voting options.",
      );
    } finally {
      setSavingConfiguration(false);
    }
  };

  // Summary statistics
  const totalVotes = dishes.reduce((acc, d) => acc + d.likes + d.dislikes, 0);
  const totalLikes = dishes.reduce((acc, d) => acc + d.likes, 0);
  const overallApproval = totalVotes > 0 ? Math.round((totalLikes / totalVotes) * 100) : 0;
  const approvedCount = dishes.filter((d) => d.approvedForTomorrow).length;
  const topVotedDish = [...dishes].sort((a, b) => b.likes - a.likes)[0];

  // ==============================================================
  // ADMIN MANAGEMENT MODE (/admin/menu-voting)
  // ==============================================================
  if (management) {
    return (
      <div className="space-y-8 text-slate-900">
        {/* Top Header Card */}
        <div className="relative overflow-hidden rounded-3xl border-2 border-emerald-300 bg-white p-6 shadow-md sm:p-8">
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
            <div>
              <div className="flex items-center gap-2">
                <span className="flex h-3 w-3 rounded-full bg-emerald-500 animate-pulse" />
                <p className="text-xs font-black uppercase tracking-widest text-emerald-700">
                  {adminPoll?.restaurant.name ?? "Restaurant"} • Admin Opinion Center
                </p>
              </div>
              <h1 className="mt-2 text-3xl font-black text-slate-900 sm:text-4xl">
                Tomorrow's Menu Voting & Decision
              </h1>
              <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600 font-medium">
                Review live student likes and dislikes. Decide which candidate dishes to approve for tomorrow's official cooking menu.
              </p>
            </div>

            <div className="flex flex-wrap items-end gap-3">
              <label className="text-xs font-bold uppercase tracking-wider text-slate-600">
                Restaurant
                <select
                  aria-label="Select restaurant for menu voting"
                  className="mt-1 block min-w-56 rounded-xl border-2 border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-900"
                  value={restaurantId ?? ""}
                  disabled={!restaurants.length}
                  onChange={(event) => {
                    const selectedId = event.target.value;
                    storeSelectedRestaurantId(selectedId);
                    setAdminLoading(true);
                    setAdminError("");
                    setRestaurantId(selectedId);
                    setDishes([]);
                    setAdminPoll(null);
                    setActiveCategory("All");
                    setSearch("");
                    setSaveNotice("");
                  }}
                >
                  {restaurants.map((restaurant) => (
                    <option key={restaurant.id} value={restaurant.id}>
                      {restaurant.name}
                    </option>
                  ))}
                </select>
              </label>
              <Link
                to="/admin/menu"
                className="flex items-center gap-2 rounded-2xl border-2 border-amber-400 bg-amber-500 px-5 py-3.5 text-base font-black text-slate-950 shadow-md hover:brightness-105 active:scale-95 transition"
              >
                Manage Menu Items
              </Link>
              <button
                type="button"
                onClick={() => void handlePublishMenu()}
                disabled={adminLoading || savingConfiguration || restaurantId === null}
                className="flex items-center gap-2 rounded-2xl bg-gradient-to-r from-emerald-600 via-emerald-500 to-teal-600 px-6 py-3.5 text-base font-black text-white shadow-md hover:brightness-105 active:scale-95 transition"
              >
                <span>{savingConfiguration ? "Saving..." : "Save Voting Menu"}</span>
              </button>
            </div>
          </div>
        </div>

        {adminError && (
          <p role="alert" className="rounded-2xl border-2 border-rose-300 bg-rose-50 p-4 text-sm font-bold text-rose-800">
            {adminError}
          </p>
        )}

        {!adminLoading && restaurants.length === 0 && !adminError && (
          <p className="rounded-2xl border-2 border-dashed border-slate-300 bg-white p-8 text-center text-slate-600">
            No restaurant access is available for this account.
          </p>
        )}

        {/* Save Notice Alert */}
        {saveNotice && (
          <div
            role="status"
            className="flex items-center justify-between rounded-2xl border-2 border-emerald-400 bg-emerald-50 p-4 text-base font-black text-emerald-900 shadow-md animate-fade-in"
          >
            <span>{saveNotice}</span>
            <button
              type="button"
              onClick={() => setSaveNotice("")}
              className="rounded-lg bg-emerald-200 px-3 py-1 text-sm font-bold text-emerald-900 hover:bg-emerald-300"
            >
              ✕
            </button>
          </div>
        )}

        {/* 10-Foot Distance Stats Cards */}
        <section className="grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-4">
          <div className="rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-md transition hover:border-amber-400">
            <div className="flex items-center justify-between">
              <p className="text-xs font-black uppercase tracking-wider text-slate-500">
                Total Student Votes
              </p>
              <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-amber-50 text-2xl text-amber-600 border border-amber-200">
                🗳️
              </span>
            </div>
            <p className="mt-3 text-4xl font-black text-amber-700">
              {totalVotes.toLocaleString()}
            </p>
            <p className="mt-1 text-xs text-slate-500 font-medium">Cast across all candidate dishes</p>
          </div>

          <div className="rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-md transition hover:border-emerald-400">
            <div className="flex items-center justify-between">
              <p className="text-xs font-black uppercase tracking-wider text-slate-500">
                Overall Student Approval
              </p>
              <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-emerald-50 text-2xl text-emerald-600 border border-emerald-200">
                👍
              </span>
            </div>
            <p className="mt-3 text-4xl font-black text-emerald-700">
              {overallApproval}%
            </p>
            <p className="mt-1 text-xs text-slate-500 font-medium">{totalLikes} likes vs {totalVotes - totalLikes} dislikes</p>
          </div>

          <div className="rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-md transition hover:border-sky-400">
            <div className="flex items-center justify-between">
              <p className="text-xs font-black uppercase tracking-wider text-slate-500">
                Approved for Tomorrow
              </p>
              <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-sky-50 text-2xl text-sky-600 border border-sky-200">
                🍽️
              </span>
            </div>
            <p className="mt-3 text-4xl font-black text-sky-700">
              {approvedCount} <span className="text-xl text-slate-400 font-bold">/ {dishes.length}</span>
            </p>
            <p className="mt-1 text-xs text-slate-500 font-medium">Will be featured on kiosk menu</p>
          </div>

          <div className="rounded-3xl border-2 border-slate-200 bg-white p-6 shadow-md transition hover:border-purple-400">
            <div className="flex items-center justify-between">
              <p className="text-xs font-black uppercase tracking-wider text-slate-500">
                #1 Student Favorite
              </p>
              <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-purple-50 text-2xl text-purple-600 border border-purple-200">
                👑
              </span>
            </div>
            <p className="mt-3 truncate text-2xl font-black text-slate-900" title={topVotedDish?.name}>
              {topVotedDish?.name ?? "None"}
            </p>
            <p className="mt-1 text-xs font-bold text-amber-700">
              {topVotedDish ? `${topVotedDish.likes} student votes` : ""}
            </p>
          </div>
        </section>

        {/* Filter Controls & Search */}
        <section className="rounded-3xl border-2 border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex flex-wrap gap-2">
              {categories.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setActiveCategory(cat)}
                  className={`rounded-2xl px-5 py-3 text-sm font-black transition ${
                    activeCategory === cat
                      ? "bg-gradient-to-r from-amber-500 to-orange-500 text-white shadow-md"
                      : "border-2 border-slate-200 bg-white text-slate-700 hover:border-amber-400 hover:text-amber-900"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-3">
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search candidate dish..."
                className="w-full rounded-2xl border-2 border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-900 outline-none focus:border-amber-500 sm:w-72"
              />
            </div>
          </div>
        </section>

        {/* Interactive Decision Table / Grid */}
        <section className="overflow-hidden rounded-3xl border-2 border-slate-200 bg-white shadow-md">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px] text-left">
              <thead>
                <tr className="border-b-2 border-amber-300 bg-amber-50 text-xs font-black uppercase tracking-wider text-amber-900">
                  <th className="px-6 py-5">Dish</th>
                  <th className="px-6 py-5">Category</th>
                  <th className="px-6 py-5">Price</th>
                  <th className="px-6 py-5">Student Likes 👍</th>
                  <th className="px-6 py-5">Dislikes 👎</th>
                  <th className="px-6 py-5">Approval Rate</th>
                  <th className="px-6 py-5">Verdict</th>
                  <th className="px-6 py-5 text-center">Include Tomorrow?</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-sm">
                {filteredDishes.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-6 py-10 text-center text-slate-600">
                      {adminLoading ? (
                        "Loading restaurant voting menu..."
                      ) : adminPoll?.options.length ? (
                        "No dishes match this filter."
                      ) : (
                        <>
                          No active menu items are available for this restaurant.{" "}
                          <Link to="/admin/menu" className="font-bold text-amber-700 underline">
                            Add menu items
                          </Link>{" "}
                          first.
                        </>
                      )}
                    </td>
                  </tr>
                ) : filteredDishes.map((dish) => {
                  const dishTotal = dish.likes + dish.dislikes;
                  const rate = dishTotal > 0 ? Math.round((dish.likes / dishTotal) * 100) : 0;
                  const isHighDemand = rate >= 75 && dish.likes >= 50;

                  return (
                    <tr
                      key={dish.id}
                      className={`transition hover:bg-amber-50/40 ${
                        dish.approvedForTomorrow ? "bg-emerald-50/50" : ""
                      }`}
                    >
                      <td className="px-6 py-4">
                        <div className="flex items-center gap-4">
                          <img
                            src={dish.imageUrl}
                            alt=""
                            onError={(event) => {
                              event.currentTarget.onerror = null;
                              event.currentTarget.src = "/images/canteen_blurred.jpg";
                            }}
                            className="h-16 w-16 rounded-2xl border-2 border-slate-200 bg-white object-contain shadow-sm"
                          />
                          <div>
                            <p className="text-base font-black text-slate-900">{dish.name}</p>
                            <p className="text-xs text-slate-500 max-w-xs truncate">{dish.description}</p>
                          </div>
                        </div>
                      </td>

                      <td className="px-6 py-4">
                        <span className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-bold text-slate-700">
                          {dish.category}
                        </span>
                      </td>

                      <td className="px-6 py-4 text-base font-black text-amber-700">
                        ₹{dish.price}
                      </td>

                      <td className="px-6 py-4 font-black text-emerald-700 text-lg">
                        👍 {dish.likes}
                      </td>

                      <td className="px-6 py-4 font-black text-rose-600 text-lg">
                        👎 {dish.dislikes}
                      </td>

                      <td className="px-6 py-4 min-w-44">
                        <div className="flex items-center gap-3">
                          <div className="h-3 flex-1 rounded-full bg-slate-100 overflow-hidden border border-slate-200">
                            <div
                              className={`h-full rounded-full transition-all duration-500 ${
                                rate >= 70
                                  ? "bg-emerald-500"
                                  : rate >= 50
                                    ? "bg-amber-500"
                                    : "bg-rose-500"
                              }`}
                              style={{ width: `${rate}%` }}
                            />
                          </div>
                          <span className="text-sm font-black text-slate-900">{rate}%</span>
                        </div>
                      </td>

                      <td className="px-6 py-4">
                        {isHighDemand ? (
                          <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-300 bg-amber-100 px-3 py-1 text-xs font-black text-amber-900">
                            🔥 High Demand
                          </span>
                        ) : rate >= 60 ? (
                          <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-300 bg-emerald-100 px-3 py-1 text-xs font-black text-emerald-900">
                            ✓ Positive
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-300 bg-rose-100 px-3 py-1 text-xs font-black text-rose-900">
                            ⚠️ Low Demand
                          </span>
                        )}
                      </td>

                      <td className="px-6 py-4 text-center">
                        <button
                          type="button"
                          onClick={() => toggleTomorrowApproval(dish.id)}
                          className={`rounded-2xl px-5 py-2.5 text-xs font-black uppercase tracking-wider transition active:scale-95 ${
                            dish.approvedForTomorrow
                              ? "border-2 border-emerald-500 bg-emerald-600 text-white shadow-md"
                              : "border-2 border-slate-200 bg-slate-100 text-slate-600 hover:border-slate-300 hover:bg-slate-200"
                          }`}
                        >
                          {dish.approvedForTomorrow ? "✓ Approved" : "✕ Skip"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

      </div>
    );
  }

  // ==============================================================
  // CUSTOMER / STUDENT KIOSK MODE (/menu-voting) - 10-Foot Distance
  // ==============================================================
  return (
    <main className="min-h-screen bg-white px-4 py-8 text-slate-900 sm:px-8">
      <div className="mx-auto max-w-7xl">
        {/* Top Kiosk Navigation Header */}
        <header className="mb-8 flex flex-wrap items-center justify-between gap-4 rounded-3xl border-2 border-slate-200 bg-white/95 p-6 shadow-md backdrop-blur-xl">
          <div className="flex items-center gap-4">
            <Link
              to="/"
              className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-tr from-amber-500 to-orange-500 text-3xl font-black text-white shadow-lg shadow-amber-500/25 transition hover:scale-105"
            >
              Q
            </Link>
            <div>
              <div className="flex items-center gap-2">
                <span className="flex h-3 w-3 rounded-full bg-emerald-500 animate-pulse" />
                <p className="text-xs font-black uppercase tracking-widest text-amber-700 sm:text-sm">
                  RV College of Engineering Canteen
                </p>
              </div>
              <h1 className="text-2xl font-black text-slate-900 sm:text-4xl">
                Tomorrow's Menu Poll 🗳️
              </h1>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <Link
              to="/order"
              className="rounded-2xl bg-gradient-to-r from-amber-500 to-orange-500 px-6 py-3.5 text-base font-black text-white shadow-md transition hover:brightness-105 active:scale-95"
            >
              🍽️ Order Today's Food →
            </Link>
            <Link
              to="/"
              className="rounded-2xl border-2 border-slate-200 bg-white px-5 py-3.5 text-sm font-bold text-slate-700 hover:bg-slate-100"
            >
              ← Kiosk Home
            </Link>
          </div>
        </header>

        {/* 10-Foot Hero Prompt */}
        <div className="mb-8 text-center">
          <p className="text-xl font-black text-slate-900 sm:text-3xl">
            Vote Like 👍 or Dislike 👎 to decide which special dishes the canteen chef should cook tomorrow!
          </p>
          <p className="mt-2 text-base font-medium text-slate-600">
            Student opinions are directly monitored by admin to finalize tomorrow's fresh batch.
          </p>
        </div>

        {/* Category Pills Filter */}
        <div className="mb-8 flex gap-3 overflow-x-auto pb-2 scrollbar-none">
          {categories.map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setActiveCategory(cat)}
              className={`shrink-0 rounded-2xl px-6 py-3.5 text-base font-black transition-all ${
                activeCategory === cat
                  ? "bg-gradient-to-r from-amber-500 to-orange-500 text-white shadow-lg shadow-amber-500/30 scale-105"
                  : "border-2 border-slate-200 bg-white text-slate-700 hover:border-amber-400 hover:text-amber-900"
              }`}
            >
              {cat}
            </button>
          ))}
        </div>

        {/* 10-Foot Distance Candidate Cards Grid */}
        <section className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          {filteredDishes.map((dish) => {
            const userVote = userVotes[dish.id];
            const dishTotal = dish.likes + dish.dislikes;
            const approvalRate = dishTotal > 0 ? Math.round((dish.likes / dishTotal) * 100) : 0;

            return (
              <article
                key={dish.id}
                className="group relative flex flex-col justify-between overflow-hidden rounded-3xl border-2 border-slate-200 bg-white shadow-md transition-all duration-300 hover:-translate-y-2 hover:border-emerald-400 hover:shadow-2xl"
              >
                {/* Image Header with Category Chip */}
                <div className="relative flex h-60 w-full items-center justify-center overflow-hidden bg-white">
                  <img
                    src={dish.imageUrl}
                    alt={dish.name}
                    onError={(event) => {
                      event.currentTarget.onerror = null;
                      event.currentTarget.src = "/images/canteen_blurred.jpg";
                    }}
                    className="h-full w-full p-2 object-contain"
                    loading="lazy"
                  />

                  <div className="absolute top-4 left-4 rounded-xl border border-slate-200 bg-white/95 px-3.5 py-1.5 shadow">
                    <span className="text-xs font-black uppercase tracking-wider text-amber-700">
                      {dish.category}
                    </span>
                  </div>

                </div>

                {/* Content & Live Meter */}
                <div className="flex flex-1 flex-col justify-between p-6">
                  <div>
                    <h2 className="text-2xl font-black text-slate-900">{dish.name}</h2>
                    <p className="mt-2 line-clamp-2 text-sm font-medium text-slate-600">{dish.description}</p>

                    {/* Live Student Approval Meter */}
                    <div className="mt-5 rounded-2xl border border-slate-200 bg-slate-50 p-4">
                      <div className="flex items-center justify-between text-xs font-black text-slate-700 mb-2">
                        <span>Live Approval for Tomorrow</span>
                        <span className="text-amber-700 text-sm font-black">{approvalRate}% ({dish.likes} Likes)</span>
                      </div>
                      <div className="h-3.5 w-full rounded-full bg-slate-200 overflow-hidden border border-slate-300">
                        <div
                          className={`h-full rounded-full transition-all duration-500 ${
                            approvalRate >= 70
                              ? "bg-gradient-to-r from-emerald-500 to-teal-500"
                              : approvalRate >= 50
                                ? "bg-gradient-to-r from-amber-500 to-orange-500"
                                : "bg-gradient-to-r from-rose-500 to-red-500"
                          }`}
                          style={{ width: `${approvalRate}%` }}
                        />
                      </div>
                    </div>
                  </div>

                  {/* Like / Dislike Voting Buttons */}
                  <div className="mt-6 border-t border-slate-100 pt-4">
                    <p className="text-xs font-black uppercase tracking-wider text-slate-500 mb-3 text-center">
                      Do you want this dish tomorrow?
                    </p>
                    <div className="grid grid-cols-2 gap-3">
                      <button
                        type="button"
                        onClick={() => handleVote(dish.id, "LIKE")}
                        className={`flex items-center justify-center gap-2 rounded-2xl py-4 text-base font-black transition-all duration-200 active:scale-95 ${
                          userVote === "LIKE"
                            ? "border-2 border-emerald-500 bg-emerald-600 text-white shadow-lg"
                            : "border-2 border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100"
                        }`}
                      >
                        <span className="text-2xl">👍</span>
                        <span>Like ({dish.likes})</span>
                      </button>

                      <button
                        type="button"
                        onClick={() => handleVote(dish.id, "DISLIKE")}
                        className={`flex items-center justify-center gap-2 rounded-2xl py-4 text-base font-black transition-all duration-200 active:scale-95 ${
                          userVote === "DISLIKE"
                            ? "border-2 border-rose-500 bg-rose-600 text-white shadow-lg"
                            : "border-2 border-rose-300 bg-rose-50 text-rose-800 hover:bg-rose-100"
                        }`}
                      >
                        <span className="text-2xl">👎</span>
                        <span>Dislike ({dish.dislikes})</span>
                      </button>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
        </section>
      </div>
    </main>
  );
}
