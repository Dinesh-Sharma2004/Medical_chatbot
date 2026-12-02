import React, { useState, useEffect, useRef } from "react";
import {
  Routes,
  Route,
  Link,
  useNavigate,
  useLocation,
  Navigate,
} from "react-router-dom";
import {
  LayoutDashboard,
  FileStack,
  MessageCircle,
  Layers,
  Settings,
  LogIn,
  ChevronRight,
  BookOpen,
  FileText,
  ArrowRight,
} from "lucide-react";
import ChatPage from "./pages/ChatPage";
import StudyTools from "./pages/StudyTools";
import UploadPage from "./pages/UploadPage";
import AuthPanel from "./components/AuthPanel";
import ToastContainer, { pushToast } from "./components/ToastContainer";
import { useChatHistory } from "./hooks/useChatHistory";
import { useMultiUpload } from "./hooks/useMultiUpload";
import { getCurrentUser } from "./api";
import {
  Brand,
  ThemeSwitch,
  DeskHome,
  Modal,
  Status,
  Storage,
  remaining,
} from "./components/Desk";
const nav = [
  ["/", "Dashboard", LayoutDashboard],
  ["/upload", "My library", FileStack],
  ["/chat", "Study chat", MessageCircle],
  ["/study", "Study tools", Layers],
  ["/profile", "Settings", Settings],
];
function Overview({ token }) {
  const { library, error } = useMultiUpload(token);
  if (!library)
    return <p role="status">{error || "Loading your study overview…"}</p>;
  const docs = library.documents;
  return (
    <>
      <div className="section-head">
        <h2>Library overview</h2>
        <Link to="/upload">View library →</Link>
      </div>
      <section className="panel">
        <div className="summary-line">
          <b>{docs.length} PDFs</b>
          <span>
            {docs.filter((d) => d.index_status === "completed").length} active
            indexes
          </span>
          <span>
            {docs.filter((d) => d.index_status === "expired").length} expired
          </span>
        </div>
        <Storage data={library.summary} />
      </section>
      <div className="section-head">
        <h2>Recent documents</h2>
      </div>
      {[...docs]
        .sort(
          (a, b) =>
            (b.indexed_at || b.created_at) - (a.indexed_at || a.created_at),
        )
        .slice(0, 4)
        .map((d) => (
          <Link className="doc-line" key={d.id} to={"/upload#doc-" + d.id}>
            <FileText />
            <strong>{d.filename}</strong>
            <Status value={d.index_status} />
            <small>
              {new Date(d.created_at * 1000).toLocaleDateString()} ·{" "}
              {remaining(d)}
            </small>
            <ChevronRight size={16} />
          </Link>
        ))}
      {!docs.length && (
        <div className="panel">
          Your uploaded PDFs will appear here.{" "}
          <Link to="/upload">Add your first PDF →</Link>
        </div>
      )}
    </>
  );
}
function Preferences({ user, token, logout }) {
  const { library, error } = useMultiUpload(token);
  return (
    <>
      <h1>Settings</h1>
      <div className="settings-grid">
        <section className="panel">
          <h2>Account</h2>
          <strong>{user.name}</strong>
          <p>{user.email}</p>
          <button onClick={logout}>Sign out</button>
        </section>
        <section className="panel">
          <h2>Appearance</h2>
          <p>Switch between light and dark themes.</p>
          <ThemeSwitch />
        </section>
        <section className="panel">
          <h2>Document storage</h2>
          {library ? (
            <Storage data={library.summary} />
          ) : (
            <p role="status">{error || "Loading storage…"}</p>
          )}
        </section>
        <section className="panel">
          <h2>Privacy and retention</h2>
          <p>
            Chats clear when you refresh. Export a copy to keep it. Indexes
            expire after two hours. Original PDFs stay in your library until you
            delete them.
          </p>
          <p>
            For medical education. Consult a qualified clinician for diagnosis
            or treatment.
          </p>
        </section>
      </div>
    </>
  );
}
function Workspace({ token, user, logout, go }) {
  const history = useChatHistory();
  return (
    <Routes>
      <Route
        path="/"
        element={
          <DeskHome user={user} go={go}>
            <Overview token={token} />
          </DeskHome>
        }
      />
      <Route path="/upload" element={<UploadPage token={token} />} />
      <Route
        path="/chat"
        element={<ChatPage token={token} history={history} />}
      />
      <Route path="/study" element={<StudyTools token={token} />} />
      <Route
        path="/profile"
        element={<Preferences {...{ user, token, logout }} />}
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
const KEY = "medibot_auth_token";
export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem(KEY) || ""),
    [user, setUser] = useState(null),
    [ready, setReady] = useState(!token),
    [target, setTarget] = useState(null);
  const navigate = useNavigate(),
    { pathname } = useLocation();
  useEffect(() => {
    let live = true;
    if (token)
      getCurrentUser(token)
        .then((r) => {
          if (live) setUser(r.user);
        })
        .catch(() => {
          if (live) {
            localStorage.removeItem(KEY);
            setToken("");
            setUser(null);
          }
        })
        .finally(() => {
          if (live) setReady(true);
        });
    return () => {
      live = false;
    };
  }, [token]);
  function go(path) {
    if (user || path === "/") navigate(path);
    else setTarget(path);
  }
  function auth(session) {
    localStorage.setItem(KEY, session.token);
    setUser(session.user);
    setToken(session.token);
    setReady(true);
    navigate(target || pathname);
    setTarget(null);
  }
  function logout() {
    localStorage.removeItem(KEY);
    setToken("");
    setUser(null);
    navigate("/");
    pushToast({ title: "Signed out", msg: "Your session has ended." });
  }
  const scrollSurface = useRef(null);
  useEffect(() => {
    scrollSurface.current?.scrollTo(0, 0);
    window.scrollTo(0, 0);
  }, [pathname]);
  const current = nav.find(([p]) => p === pathname)?.[1] || "Dashboard";
  const links = nav.map(([path, title, Icon]) => (
    <a
      href={path}
      key={path}
      aria-current={(user ? pathname : "/") === path ? "page" : undefined}
      onClick={(e) => {
        e.preventDefault();
        go(path);
      }}
    >
      <Icon size={20} />
      <span>{title}</span>
    </a>
  ));
  return (
    <div className="shell">
      <aside className="rail">
        <Link to="/" aria-label="Medibot dashboard">
          <Brand />
        </Link>
        <div className="rail-label">WORKSPACE</div>
        <nav aria-label="Workspace navigation">{links}</nav>
        <div className="rail-foot">
          <BookOpen size={20} />
          <span>Medical study companion</span>
        </div>
      </aside>
      <div className="surface" ref={scrollSurface}>
        <header className="topbar">
          <span className="crumb">
            <LayoutDashboard size={16} /> Workspace <ChevronRight size={14} />{" "}
            <b>{user ? current : "Dashboard"}</b>
          </span>
          <Link to="/" className="mobile-brand">
            <Brand />
          </Link>
          <div className="row">
            <ThemeSwitch />
            {user ? (
              <Link
                className="account"
                to="/profile"
                aria-label="Account settings"
              >
                {(user.name || user.email)[0].toUpperCase()}
              </Link>
            ) : (
              <button className="signin" onClick={() => setTarget(pathname)}>
                <LogIn size={15} /> Sign in
              </button>
            )}
          </div>
        </header>
        <main className={"main " + (pathname === "/chat" ? "chat-main" : "")}>
          {!ready ? (
            <p role="status">Opening your desk…</p>
          ) : user ? (
            <Workspace key={user.id} {...{ token, user, logout, go }} />
          ) : (
            <DeskHome go={go}>
              <div className="guest-note">
                <FileText size={19} />
                <span>Sign in to keep your PDFs in a private library.</span>
                <button onClick={() => setTarget("/upload")}>
                  Open library <ArrowRight size={14} />
                </button>
              </div>
            </DeskHome>
          )}
        </main>
      </div>
      <nav className="mobile-nav" aria-label="Mobile navigation">
        {links}
      </nav>
      {target !== null && (
        <Modal title="Welcome to Medibot" close={() => setTarget(null)}>
          <AuthPanel onAuth={auth} />
        </Modal>
      )}
      <ToastContainer />
    </div>
  );
}
