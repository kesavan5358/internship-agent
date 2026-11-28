import { useEffect, useState } from "react";
import { ApiError, request } from "@/lib/api";

export function useData<T>(path: string, epoch: number) {
  const [state, setState] = useState<{
    path: string;
    data?: T;
    loaded: boolean;
    error: string;
  }>({ path, loaded: false, error: "" });
  useEffect(() => {
    let active = true;
    // A same-path refetch keeps the loaded value visible; clear only the error.
    setState((current) =>
      current.path === path && current.error
        ? { ...current, error: "" }
        : current,
    );
    request<T>(path)
      .then((value) => {
        if (active)
          setState({ path, data: value, loaded: true, error: "" });
      })
      .catch((e) => {
        if (!active) return;
        const message =
          e instanceof ApiError && e.status === 404
            ? "Unavailable · pending backend support."
            : e.message;
        // A failed background refetch keeps the loaded value and surfaces the
        // error; an initial failure has no value to keep.
        setState((current) =>
          current.path === path
            ? { ...current, error: message }
            : { path, loaded: false, error: message },
        );
      });
    return () => {
      active = false;
    };
  }, [path, epoch]);
  // Data belongs to the path that produced it, so a different query never
  // renders the previous query's records while its first response is pending.
  const current = state.path === path ? state : undefined;
  return {
    data: current?.data,
    error: current?.error ?? "",
    loading: !current || (!current.loaded && !current.error),
  };
}
