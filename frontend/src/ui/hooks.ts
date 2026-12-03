import { useCallback, useEffect, useRef, useState } from "react";

/** 取失败后多久重试。 */
const RETRY_MS = 10_000;

/** 定时轮询：页面每 10 秒拉一次（失败了最多 10 秒后重试）。返回 refresh 以便操作后立即刷新。 */
export function usePoll<T>(load: () => Promise<T>, intervalMs = 10_000, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const loadRef = useRef(load);
  loadRef.current = load;
  /** 取一次；成功返回 true。 */
  const fetchOnce = useCallback(async () => {
    try {
      setData(await loadRef.current());
      setError(null);
      return true;
    } catch (e) {
      setError(e);
      return false;
    }
  }, []);
  const refresh = useCallback(async () => {
    await fetchOnce();
  }, [fetchOnce]);
  useEffect(() => {
    // 失败了不按原来的间隔等（地图一小时才取一次），过一会儿就重试，服务器恢复后页面自己好
    let timer = 0;
    let live = true;
    const tick = async () => {
      const ok = await fetchOnce();
      if (live) timer = window.setTimeout(() => void tick(), ok ? intervalMs : Math.min(intervalMs, RETRY_MS));
    };
    void tick();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetchOnce, intervalMs, ...deps]);
  return { data, error, refresh, setData };
}

/** 包装一个异步操作：进行中状态和错误。 */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const run = useCallback(async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    setBusy(true);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      setError(e);
      return undefined;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, run, setError };
}
