import { Routes, Route, Navigate } from "react-router-dom";
import AppLayout from "./components/layout/AppLayout";
import DashboardPage from "./pages/DashboardPage";
import FundDetailPage from "./pages/FundDetailPage";
import ManagePage from "./pages/ManagePage";
import PortfolioPage from "./pages/PortfolioPage";
import { isSnapshotDataMode } from "./api/snapshot";

export default function App() {
  const snapshotMode = isSnapshotDataMode();
  return (
    <Routes>
      <Route element={<AppLayout />}>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/fund/:code" element={<FundDetailPage />} />
        <Route path="/manage" element={snapshotMode ? <Navigate to="/" replace /> : <ManagePage />} />
        <Route path="/portfolio" element={snapshotMode ? <Navigate to="/" replace /> : <PortfolioPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
