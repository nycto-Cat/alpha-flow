import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { wsUrl } from "../lib/api";

export type NotifyStatus = "connecting" | "connected" | "disconnected";

type NotifyMessageHandler = (data: Record<string, unknown>) => void;

type NotifyConnectionValue = {
  status: NotifyStatus;
  connected: boolean;
  subscribe: (handler: NotifyMessageHandler) => () => void;
};

const NotifyConnectionContext = createContext<NotifyConnectionValue | null>(null);

const PING_MS = 25_000;
const RECONNECT_MS = 1_500;

export function NotifyConnectionProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<NotifyStatus>("connecting");
  const wsRef = useRef<WebSocket | null>(null);
  const intentionalCloseRef = useRef(false);
  const reconnectTimer = useRef<number | null>(null);
  const handlersRef = useRef(new Set<NotifyMessageHandler>());

  const subscribe = useCallback((handler: NotifyMessageHandler) => {
    handlersRef.current.add(handler);
    return () => {
      handlersRef.current.delete(handler);
    };
  }, []);

  useEffect(() => {
    intentionalCloseRef.current = false;

    const clearReconnect = () => {
      if (reconnectTimer.current != null) {
        window.clearTimeout(reconnectTimer.current);
        reconnectTimer.current = null;
      }
    };

    const connect = () => {
      if (intentionalCloseRef.current) return;
      if (wsRef.current && wsRef.current.readyState <= WebSocket.OPEN) return;

      setStatus((prev) => (prev === "connected" ? prev : "connecting"));
      const ws = new WebSocket(wsUrl("/ws/notify"));
      wsRef.current = ws;

      ws.onopen = () => {
        setStatus("connected");
      };

      ws.onclose = () => {
        setStatus("disconnected");
        wsRef.current = null;
        if (intentionalCloseRef.current) return;
        clearReconnect();
        reconnectTimer.current = window.setTimeout(connect, RECONNECT_MS);
      };

      ws.onerror = () => {
        setStatus("disconnected");
      };

      ws.onmessage = (evt) => {
        try {
          const data = JSON.parse(String(evt.data)) as Record<string, unknown>;
          if (data.type === "pong") return;
          for (const handler of handlersRef.current) {
            handler(data);
          }
        } catch {
          /* ignore malformed */
        }
      };
    };

    connect();

    const ping = window.setInterval(() => {
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send("ping");
      }
    }, PING_MS);

    return () => {
      intentionalCloseRef.current = true;
      clearReconnect();
      window.clearInterval(ping);
      const ws = wsRef.current;
      wsRef.current = null;
      ws?.close();
    };
  }, []);

  const value: NotifyConnectionValue = {
    status,
    connected: status === "connected",
    subscribe,
  };

  return (
    <NotifyConnectionContext.Provider value={value}>{children}</NotifyConnectionContext.Provider>
  );
}

export function useNotifyConnection(): NotifyConnectionValue {
  const ctx = useContext(NotifyConnectionContext);
  if (!ctx) {
    throw new Error("useNotifyConnection must be used within NotifyConnectionProvider");
  }
  return ctx;
}
