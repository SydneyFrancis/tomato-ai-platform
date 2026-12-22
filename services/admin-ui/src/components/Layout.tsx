import { NavLink, Outlet } from "react-router-dom";

const links = [
  { to: "/", label: "Dashboard" },
  { to: "/teams", label: "Teams" },
  { to: "/pricing", label: "Pricing" },
  { to: "/prompts", label: "Prompts" },
  { to: "/evals", label: "Evals" },
];

export default function Layout() {
  return (
    <div className="min-h-screen flex">
      <aside className="w-56 bg-gray-900 text-white flex flex-col">
        <div className="p-4 border-b border-gray-700">
          <h1 className="text-xl font-bold tracking-tight">
            <span className="text-tomato-400">Tomato</span> AI
          </h1>
          <p className="text-xs text-gray-400 mt-1">Admin console</p>
        </div>
        <nav className="flex-1 py-4">
          {links.map((l) => (
            <NavLink
              key={l.to}
              to={l.to}
              end={l.to === "/"}
              className={({ isActive }) =>
                `block px-4 py-2 text-sm ${
                  isActive
                    ? "bg-gray-800 text-white border-l-2 border-tomato-400"
                    : "text-gray-300 hover:bg-gray-800 hover:text-white border-l-2 border-transparent"
                }`
              }
            >
              {l.label}
            </NavLink>
          ))}
        </nav>
        <div className="p-4 text-xs text-gray-500">v0.1.0</div>
      </aside>
      <main className="flex-1 p-6 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}
