import { useEffect, useState } from "react";
import { Minus, Plus, Trash2, X } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useCart } from "../context/CartContext";
import { api } from "../services/api";
import { formatCurrency } from "../utils/formatters";

export default function CartDrawer({ onOrderPlaced }) {
  const { user } = useAuth();
  const {
    cart,
    subtotal,
    isDrawerOpen,
    closeDrawer,
    updateQuantity,
    clearCart,
    resetLocalCart,
  } = useCart();

  const [deliveryAddress, setDeliveryAddress] = useState(user?.address || "");
  const [notes, setNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (user?.address && !deliveryAddress) {
      setDeliveryAddress(user.address);
    }
  }, [user?.address, deliveryAddress]);

  if (!isDrawerOpen) return null;

  const deliveryFee = cart.items.length ? 2.99 : 0;
  const tax = Number((subtotal * 0.08).toFixed(2));
  const estimatedTotal = Number((subtotal + deliveryFee + tax).toFixed(2));

  async function handleCheckout(e) {
    e.preventDefault();
    setError("");
    const addressToUse = (deliveryAddress || user?.address || "").trim();
    if (!addressToUse) {
      setError("Please enter a delivery address.");
      return;
    }

    setSubmitting(true);
    try {
      const data = await api.placeOrder({
        restaurant_id: cart.restaurant_id,
        delivery_address: addressToUse,
        notes: notes.trim(),
        items: cart.items.map((item) => ({
          item_id: item.item_id,
          quantity: item.quantity,
        })),
      });
      resetLocalCart();
      setNotes("");
      closeDrawer();
      if (onOrderPlaced) onOrderPlaced(data.order);
    } catch (err) {
      setError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-navy-950/60 backdrop-blur-xs">
      <div className="flex h-full w-full max-w-md flex-col bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 bg-navy-900 px-5 py-4 text-white">
          <div>
            <h2 className="text-lg font-bold">Your Cart</h2>
            {cart.restaurant_name && (
              <p className="text-xs text-orange-300">From {cart.restaurant_name}</p>
            )}
          </div>
          <button
            type="button"
            onClick={closeDrawer}
            className="rounded-lg p-1.5 text-slate-300 hover:bg-navy-800 hover:text-white"
            aria-label="Close cart"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5">
          {cart.items.length === 0 ? (
            <div className="py-16 text-center">
              <p className="text-base font-semibold text-navy-900">Your cart is empty</p>
              <p className="mt-1 text-sm text-slate-500">
                Select a restaurant and add dishes to get started.
              </p>
            </div>
          ) : (
            <div className="space-y-3">
              {cart.items.map((item) => (
                <div
                  key={item.item_id}
                  className="flex items-center justify-between rounded-xl border border-slate-200 p-3"
                >
                  <div>
                    <p className="font-semibold text-navy-900">{item.name}</p>
                    <p className="text-xs text-slate-500">
                      {formatCurrency(item.price)} each
                    </p>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => updateQuantity(item.item_id, -1)}
                      className="rounded-md border border-slate-200 p-1 text-slate-600 hover:bg-slate-100"
                    >
                      <Minus className="h-3.5 w-3.5" />
                    </button>
                    <span className="min-w-5 text-center text-sm font-bold">
                      {item.quantity}
                    </span>
                    <button
                      type="button"
                      onClick={() => updateQuantity(item.item_id, 1)}
                      className="rounded-md border border-slate-200 p-1 text-slate-600 hover:bg-slate-100"
                    >
                      <Plus className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              ))}

              <button
                type="button"
                onClick={clearCart}
                className="inline-flex items-center gap-1.5 text-xs font-semibold text-rose-600 hover:text-rose-700"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Clear Cart
              </button>
            </div>
          )}
        </div>

        {cart.items.length > 0 && (
          <form
            onSubmit={handleCheckout}
            className="border-t border-slate-200 bg-slate-50 p-5 space-y-3"
          >
            {error && (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-700">
                {error}
              </div>
            )}

            <div>
              <label className="block text-xs font-semibold text-slate-700">
                Delivery Address
              </label>
              <input
                type="text"
                value={deliveryAddress}
                onChange={(e) => setDeliveryAddress(e.target.value)}
                placeholder="Street, apt/suite, city"
                required
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-brand-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-700">
                Delivery Instructions (optional)
              </label>
              <input
                type="text"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Gate code, leave at door..."
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-brand-500 focus:outline-none"
              />
            </div>

            <div className="space-y-1 border-t border-slate-200 pt-3 text-sm">
              <div className="flex justify-between text-slate-600">
                <span>Subtotal</span>
                <span>{formatCurrency(subtotal)}</span>
              </div>
              <div className="flex justify-between text-slate-600">
                <span>Est. Delivery + Tax (8%)</span>
                <span>{formatCurrency(deliveryFee + tax)}</span>
              </div>
              <div className="flex justify-between text-base font-extrabold text-navy-900">
                <span>Estimated Total</span>
                <span>{formatCurrency(estimatedTotal)}</span>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full rounded-xl bg-brand-500 py-3 text-sm font-bold text-white shadow-sm transition hover:bg-brand-600 disabled:opacity-60"
            >
              {submitting ? "Placing Order..." : "Place Order"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
