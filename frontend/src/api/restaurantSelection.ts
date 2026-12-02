const STORAGE_KEY = "qiosk-selected-restaurant";

/** MongoDB ObjectId: 24 hexadecimal characters. */
const OBJECT_ID = /^[0-9a-f]{24}$/i;

type RestaurantOption = {
  id: string;
  is_active?: boolean;
};

export function isObjectId(value: unknown): value is string {
  return typeof value === "string" && OBJECT_ID.test(value);
}

export function getSelectedRestaurantId(): string | null {
  const stored = window.localStorage.getItem(STORAGE_KEY);
  // Ids from before the MongoDB switch were numbers; ignore them.
  return isObjectId(stored) ? stored : null;
}

export function chooseRestaurantId(
  restaurants: RestaurantOption[],
  currentId?: string | null,
): string | null {
  const active = restaurants.filter((restaurant) => restaurant.is_active !== false);
  const preferredId = getSelectedRestaurantId();
  if (preferredId && active.some((restaurant) => restaurant.id === preferredId)) {
    return preferredId;
  }
  if (currentId && active.some((restaurant) => restaurant.id === currentId)) {
    return currentId;
  }
  return active[0]?.id ?? null;
}

export function storeSelectedRestaurantId(restaurantId: string): void {
  window.localStorage.setItem(STORAGE_KEY, restaurantId);
}
