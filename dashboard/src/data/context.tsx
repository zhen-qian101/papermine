// React access to the loaded knowledge base.
//   const kb = useData();           // everything (papers, works, maps, ...)
//   const { graph, error } = useGraph();   // graph.json, loaded on first use
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import type { GraphData } from "../types.ts";
import type { KB } from "./kb.ts";
import { loadGraph } from "./load.ts";

const DataContext = createContext<KB | null>(null);

export function DataProvider({ kb, children }: { kb: KB; children: ReactNode }) {
  return <DataContext.Provider value={kb}>{children}</DataContext.Provider>;
}

/** The loaded KB. Only valid below the root route (the loader guarantees it is present). */
export function useData(): KB {
  const kb = useContext(DataContext);
  if (!kb) throw new Error("useData() must be used inside <DataProvider> (below the root route).");
  return kb;
}

export function useGraph(): { graph: GraphData | null; error: Error | null; loading: boolean } {
  const [state, setState] = useState<{ graph: GraphData | null; error: Error | null }>({ graph: null, error: null });
  useEffect(() => {
    let alive = true;
    loadGraph().then(
      (graph) => { if (alive) setState({ graph, error: null }); },
      (error: Error) => { if (alive) setState({ graph: null, error }); },
    );
    return () => { alive = false; };
  }, []);
  return { ...state, loading: !state.graph && !state.error };
}
