import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./layouts/AppShell";
import { ChatPage } from "./pages/chat/ChatPage";
import { DashboardPage } from "./pages/DashboardPage";
import { JobsPage } from "./pages/JobsPage";
import { MemoryPage } from "./pages/MemoryPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";
import { PluginsPage } from "./pages/PluginsPage";
import { ResearchPage } from "./pages/ResearchPage";
import { RolesPage } from "./pages/RolesPage";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<DashboardPage />} />
          <Route path="chat" element={<ChatPage />} />
          <Route path="roles" element={<RolesPage />} />
          <Route path="memory" element={<MemoryPage />} />
          <Route path="research" element={<ResearchPage />} />
          <Route path="plugins" element={<PluginsPage />} />
          <Route path="jobs" element={<JobsPage />} />
          <Route path="settings" element={<PlaceholderPage title="设置" />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
