import { create } from 'zustand';

export type ToastTone = 'success' | 'info' | 'warning' | 'error';

export interface ToastItem {
  id: string;
  tone: ToastTone;
  message: string;
}

interface ToastState {
  toasts: ToastItem[];
  addToast: (tone: ToastTone, message: string, durationMs?: number) => string;
  dismissToast: (id: string) => void;
  clearToasts: () => void;
}

let seq = 0;

export const useToastStore = create<ToastState>()((set) => ({
  toasts: [],
  addToast: (tone, message, durationMs = 4500) => {
    const id = `toast-${Date.now()}-${++seq}`;
    set((state) => ({ toasts: [...state.toasts.slice(-3), { id, tone, message }] }));
    if (durationMs > 0 && typeof window !== 'undefined') {
      window.setTimeout(() => {
        set((state) => ({ toasts: state.toasts.filter((item) => item.id !== id) }));
      }, durationMs);
    }
    return id;
  },
  dismissToast: (id) =>
    set((state) => ({ toasts: state.toasts.filter((item) => item.id !== id) })),
  clearToasts: () => set({ toasts: [] }),
}));
