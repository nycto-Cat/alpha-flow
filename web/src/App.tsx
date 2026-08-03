import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./layouts/AppShell";
import { ChatPage } from "./pages/chat/ChatPage";
import { CloseMatrixPage } from "./pages/CloseMatrixPage";
import { DashboardPage } from "./pages/DashboardPage";
import { FreshnessPage } from "./pages/FreshnessPage";
import { JobsPage } from "./pages/JobsPage";
import { LogsPage } from "./pages/LogsPage";
import { MemoryPage } from "./pages/MemoryPage";
import { PaperPage } from "./pages/PaperPage";
import { PluginsPage } from "./pages/PluginsPage";
import { PredictionsPage } from "./pages/PredictionsPage";
import { PublishPage } from "./pages/PublishPage";
import { ResearchPage } from "./pages/ResearchPage";
import { RolesPage } from "./pages/RolesPage";
import { SettingsPage } from "./pages/SettingsPage";
import { StockPage } from "./pages/StockPage";
import { StocksPage } from "./pages/StocksPage";
import { TagsPage } from "./pages/TagsPage";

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
          <Route path="publish" element={<PublishPage />} />
          <Route path="predictions" element={<PredictionsPage />} />
          <Route path="research/predictions" element={<Navigate to="/predictions" replace />} />
          <Route path="plugins" element={<PluginsPage />} />
          <Route path="jobs" element={<JobsPage />} />
          <Route path="logs" element={<LogsPage />} />
          <Route path="freshness" element={<FreshnessPage />} />
          <Route path="stocks" element={<StocksPage />} />
          <Route path="market/heatmap" element={<CloseMatrixPage />} />
          <Route path="stock/:symbol" element={<StockPage />} />
          <Route path="tags" element={<TagsPage />} />
          <Route path="paper/replay" element={<PaperPage />} />
          <Route path="paper" element={<PaperPage />} />
          <Route path="research/replay" element={<Navigate to="/paper/replay" replace />} />
          <Route path="simulation/replay" element={<Navigate to="/paper/replay" replace />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
