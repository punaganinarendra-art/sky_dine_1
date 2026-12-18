import { createContext, useContext, useEffect, useState } from "react";
import { api } from "../services/api";
import { useAuth } from "./AuthContext";

const EMPTY_CART = {
  restaurant_id: null,
  restaurant_name: "",
  items: [],
};

const CartContext = createContext(null);

export function CartProvider({ children }) {
  const { user } = useAuth();
  const [cart, setCart] = useState(EMPTY_CART);
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);

  useEffect(() => {
    if (!user || user.role !== "customer") {
      setCart(EMPTY_CART);
      return;
    }

    let cancelled = false;
    api
      .getCart()
      .then((data) => {
        if (!cancelled && data.cart) {
          setCart(data.cart);
        }
      })
      .catch(() => {
        if (!cancelled) setCart(EMPTY_CART);
      });

    return () => {
      cancelled = true;
    };
  }, [user]);

  async function persistCart(nextCart) {
    setCart(nextCart);
    if (!user || user.role !== "customer") return;
    setSyncing(true);
    try {
      const data = await api.syncCart(nextCart);
      if (data.cart) setCart(data.cart);
    } finally {
      setSyncing(false);
    }
  }

  async function addItem(restaurant, menuItem) {
    const switchingRestaurant =
      cart.restaurant_id && cart.restaurant_id !== restaurant.restaurant_id;

    const baseItems = switchingRestaurant ? [] : [...cart.items];
    const existing = baseItems.find((entry) => entry.item_id === menuItem.item_id);

    if (existing) {
      existing.quantity += 1;
    } else {
      baseItems.push({
        item_id: menuItem.item_id,
        name: menuItem.name,
        price: Number(menuItem.price),
        quantity: 1,
        is_veg: Boolean(menuItem.is_veg),
      });
    }

    await persistCart({
      restaurant_id: restaurant.restaurant_id,
      restaurant_name: restaurant.name,
      items: baseItems,
    });
  }

  async function updateQuantity(itemId, delta) {
    const nextItems = cart.items
      .map((item) =>
        item.item_id === itemId ? { ...item, quantity: item.quantity + delta } : item
      )
      .filter((item) => item.quantity > 0);

    await persistCart(
      nextItems.length
        ? { ...cart, items: nextItems }
        : EMPTY_CART
    );
  }

  async function clearCart() {
    setCart(EMPTY_CART);
    if (!user || user.role !== "customer") return;
    await api.clearCart();
  }

  const itemCount = cart.items.reduce((sum, item) => sum + item.quantity, 0);
  const subtotal = cart.items.reduce(
    (sum, item) => sum + Number(item.price) * item.quantity,
    0
  );

  return (
    <CartContext.Provider
      value={{
        cart,
        itemCount,
        subtotal,
        syncing,
        isDrawerOpen,
        openDrawer: () => setIsDrawerOpen(true),
        closeDrawer: () => setIsDrawerOpen(false),
        addItem,
        updateQuantity,
        clearCart,
        resetLocalCart: () => setCart(EMPTY_CART),
      }}
    >
      {children}
    </CartContext.Provider>
  );
}

export function useCart() {
  const context = useContext(CartContext);
  if (!context) {
    throw new Error("useCart must be used inside CartProvider.");
  }
  return context;
}
