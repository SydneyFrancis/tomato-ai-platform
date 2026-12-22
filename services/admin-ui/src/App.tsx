import { BrowserRouter, Routes, Route } from "react-router-dom";
import Layout from "./components/Layout";
import Dashboard from "./pages/Dashboard";
import Teams from "./pages/Teams";
import TeamDetail from "./pages/TeamDetail";
import Pricing from "./pages/Pricing";
import Prompts from "./pages/Prompts";
import Evals from "./pages/Evals";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<Dashboard />} />
          <Route path="/teams" element={<Teams />} />
          <Route path="/teams/:teamId" element={<TeamDetail />} />
          <Route path="/pricing" element={<Pricing />} />
          <Route path="/prompts" element={<Prompts />} />
          <Route path="/evals" element={<Evals />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
