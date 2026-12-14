// React hooks. Kept apart from the components so an app can use the data
// without the UI, which is how a bigger app usually starts.

import { createContext, createElement, useCallback, useContext, useEffect,
         useMemo, useRef, useState } from "react";
import { Client } from "./client.js";

export const FolderhostContext = createContext(null);

export function FolderhostProvider({ url, token, workspace = null, client = null,
                                     children }) {
  const value = useMemo(
    () => client || new Client({ url, token, workspace }),
    [client, url, token, workspace]);
  return createElement(FolderhostContext.Provider, { value }, children);
}

export function useFolderhost() {
  const client = useContext(FolderhostContext);
  if (!client) throw new Error("wrap your tree in <FolderhostProvider>");
  return client;
}

/** Poll a client call. `ms = 0` disables polling and fetches once.
 *
 * `initial` is what to render before the first answer arrives - which matters
 * for server rendering and for the first paint, where there is no effect yet
 * and an empty pane is all a naive hook would show.
 */
export function usePolling(fn, deps = [], ms = 3000, initial = null) {
  const [state, setState] = useState({ data: initial, error: null,
                                       loading: initial === null });
  const alive = useRef(true);
  const fnRef = useRef(fn);
  fnRef.current = fn;

  const load = useCallback(async () => {
    try {
      const data = await fnRef.current();
      if (alive.current) setState({ data, error: null, loading: false });
    } catch (error) {
      if (alive.current) setState((s) => ({ ...s, error, loading: false }));
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    load();
    if (!ms) return () => { alive.current = false; };
    const timer = setInterval(load, ms);
    return () => { alive.current = false; clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { ...state, reload: load };
}
