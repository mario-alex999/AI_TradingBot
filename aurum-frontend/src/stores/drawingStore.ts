/**
 * Chart drawings and the Draw toolbar's state. Drawings are kept per instrument in this browser (localStorage), so
 * they show on every timeframe of that instrument, as in TradingView. They are annotations only: nothing here is sent
 * to the backend or read by any analysis, risk or trading step.
 */
import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';
import { DEFAULT_STYLE, type Drawing, type DrawingStyle, type ToolId } from '@/components/charts/drawings/types';

const UNDO_LIMIT = 50;

interface DrawingState {
  byInstrument: Record<string, Drawing[]>;
  /** Draw toolbar open under the chart toolbar. */
  toolbarOpen: boolean;
  tool: ToolId;
  style: DrawingStyle;
  /** Snap points to the nearest candle's open, high, low or close. */
  magnet: boolean;
  /** Keep the tool selected after a drawing is finished, instead of going back to the cursor. */
  keepDrawing: boolean;
  locked: boolean;
  hidden: boolean;
  selectedId: string | null;
  /** Earlier states per instrument for undo (this session only). */
  past: Record<string, Drawing[][]>;
  setToolbarOpen: (open: boolean) => void;
  setTool: (tool: ToolId) => void;
  setStyle: (patch: Partial<DrawingStyle>) => void;
  setMagnet: (v: boolean) => void;
  setKeepDrawing: (v: boolean) => void;
  setLocked: (v: boolean) => void;
  setHidden: (v: boolean) => void;
  select: (id: string | null) => void;
  add: (instrument: string, d: Drawing) => void;
  /** Replace a drawing. `record: false` for intermediate drag steps (the drag's start was recorded once). */
  update: (instrument: string, d: Drawing, record?: boolean) => void;
  /** Save the current state for undo (called once when a drag starts). */
  checkpoint: (instrument: string) => void;
  remove: (instrument: string, id: string) => void;
  clear: (instrument: string) => void;
  undo: (instrument: string) => void;
}

export const newDrawingId = () => `d${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`;

export const useDrawingStore = create<DrawingState>()(
  persist(
    (set, get) => {
      const record = (instrument: string) => {
        const s = get();
        const prev = s.past[instrument] ?? [];
        return { ...s.past, [instrument]: [...prev, s.byInstrument[instrument] ?? []].slice(-UNDO_LIMIT) };
      };
      const write = (instrument: string, list: Drawing[], withUndo = true) =>
        set((s) => ({
          past: withUndo ? record(instrument) : s.past,
          byInstrument: { ...s.byInstrument, [instrument]: list },
        }));
      const list = (instrument: string) => get().byInstrument[instrument] ?? [];
      return {
        byInstrument: {},
        toolbarOpen: false,
        tool: 'cursor',
        style: DEFAULT_STYLE,
        magnet: false,
        keepDrawing: false,
        locked: false,
        hidden: false,
        selectedId: null,
        past: {},
        setToolbarOpen: (toolbarOpen) => set(toolbarOpen ? { toolbarOpen } : { toolbarOpen, tool: 'cursor' }),
        setTool: (tool) => set({ tool, selectedId: null }),
        setStyle: (patch) => set((s) => ({ style: { ...s.style, ...patch } })),
        setMagnet: (magnet) => set({ magnet }),
        setKeepDrawing: (keepDrawing) => set({ keepDrawing }),
        setLocked: (locked) => set({ locked }),
        setHidden: (hidden) => set(hidden ? { hidden, selectedId: null } : { hidden }),
        select: (selectedId) => set({ selectedId }),
        add: (instrument, d) => write(instrument, [...list(instrument), d]),
        update: (instrument, d, withUndo = true) => write(instrument, list(instrument).map((x) => (x.id === d.id ? d : x)), withUndo),
        checkpoint: (instrument) => set({ past: record(instrument) }),
        remove: (instrument, id) => {
          write(
            instrument,
            list(instrument).filter((x) => x.id !== id),
          );
          if (get().selectedId === id) set({ selectedId: null });
        },
        clear: (instrument) => {
          if (list(instrument).length) write(instrument, []);
          set({ selectedId: null });
        },
        undo: (instrument) => {
          const prev = get().past[instrument] ?? [];
          const last = prev[prev.length - 1];
          if (!last) return;
          set((s) => ({
            past: { ...s.past, [instrument]: prev.slice(0, -1) },
            byInstrument: { ...s.byInstrument, [instrument]: last },
            selectedId: null,
          }));
        },
      };
    },
    {
      name: 'aurum.drawings',
      storage: createJSONStorage(() => localStorage),
      partialize: (s) => ({
        byInstrument: s.byInstrument,
        toolbarOpen: s.toolbarOpen,
        style: s.style,
        magnet: s.magnet,
        keepDrawing: s.keepDrawing,
        locked: s.locked,
        hidden: s.hidden,
      }),
    },
  ),
);
