import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";

type AppStatusValue = {
  message: string | null;
  setMessage: (message: string | null) => void;
};

const AppStatusContext = createContext<AppStatusValue | null>(null);

export function AppStatusProvider({ children }: { children: ReactNode }) {
  const [message, setMessageState] = useState<string | null>(null);
  const setMessage = useCallback((next: string | null) => {
    setMessageState(next);
  }, []);

  const value = useMemo(
    () => ({
      message,
      setMessage,
    }),
    [message, setMessage],
  );

  return <AppStatusContext.Provider value={value}>{children}</AppStatusContext.Provider>;
}

export function useAppStatus(): AppStatusValue {
  const ctx = useContext(AppStatusContext);
  if (!ctx) {
    throw new Error("useAppStatus must be used within AppStatusProvider");
  }
  return ctx;
}
