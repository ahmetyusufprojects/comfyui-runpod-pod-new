import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import {
  Archive, Bot, Images, Layers3, LockKeyhole, Menu, MessageSquare, Monitor,
  Settings2, Sparkles, Workflow, X,
} from "lucide-react";
import "./WorkspaceShell.css";

export type WorkspaceSection =
  | "production" | "studio" | "queue" | "library" | "archive"
  | "prompts" | "chat" | "monitor" | "settings" | "admin";

export const WorkspaceHeaderTarget = createContext<HTMLElement | null>(null);
const HeaderContext = createContext<{ target: HTMLElement | null; active: WorkspaceSection } | null>(null);
export function useWorkspaceActive(section: WorkspaceSection) { const ctx = useContext(HeaderContext); return !ctx || ctx.active === section; }
export function WorkspaceHeader({ section, children }: { section: WorkspaceSection | WorkspaceSection[]; children: ReactNode }) {
  const ctx = useContext(HeaderContext);
  if (!ctx) return <div className="workspace-header-controls">{children}</div>;
  if (!ctx.target || !(Array.isArray(section) ? section.includes(ctx.active) : section === ctx.active)) return null;
  return createPortal(<div className="workspace-header-controls">{children}</div>, ctx.target);
}

interface Props {
  active: WorkspaceSection;
  onNavigate: (section: WorkspaceSection) => void;
  userName: string;
  isAdmin: boolean;
  onLock: () => void;
  children: ReactNode;
}

const primaryItems = [
  { id: "production", label: "Üretim", Icon: Images },
  { id: "studio", label: "Prompt stüdyosu", Icon: Sparkles },
  { id: "chat", label: "Sohbet", Icon: MessageSquare },
  { id: "archive", label: "Arşiv", Icon: Archive },
] as const;

const secondaryItems = [
  { id: "queue", label: "İş kuyruğu", Icon: Workflow },
  { id: "prompts", label: "Promptlarım", Icon: Bot },
  { id: "monitor", label: "Sistem durumu", Icon: Monitor },
  { id: "settings", label: "Ayarlar", Icon: Settings2 },
] as const;

export function WorkspaceShell({ active, onNavigate, userName, isAdmin, onLock, children }: Props) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const [headerTarget, setHeaderTarget] = useState<HTMLDivElement | null>(null);

  // İçerik kaydırıldıkça üst panel bulanık/yarı saydam hâle geçer (sayfa panelin altından akar).
  useEffect(() => {
    const onScroll = (event: Event) => {
      const target = event.target;
      const y = target === document ? window.scrollY : (target as HTMLElement)?.scrollTop ?? 0;
      setScrolled(y > 4);
    };
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => document.removeEventListener("scroll", onScroll, { capture: true });
  }, []);
  const menuButton = useRef<HTMLButtonElement>(null);
  const menuPanel = useRef<HTMLElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuOpen(false);
        menuButton.current?.focus();
      }
    };
    window.addEventListener("keydown", closeOnEscape);
    window.requestAnimationFrame(() => menuPanel.current?.querySelector<HTMLButtonElement>(".workspace-nav__item")?.focus());
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [menuOpen]);

  useEffect(() => {
    document.body.classList.toggle("workspace-menu-open", menuOpen);
    return () => document.body.classList.remove("workspace-menu-open");
  }, [menuOpen]);

  const navigate = (section: WorkspaceSection) => {
    onNavigate(section);
    setMenuOpen(false);
    menuButton.current?.focus();
  };

  return <div className={`workspace-shell${active === "production" ? " workspace-shell--production" : ""}`}>
    <header className={`workspace-topbar${scrolled ? " is-scrolled" : ""}`}>
    <div ref={setHeaderTarget} className="workspace-topbar__content"/>

    <button type="button" className="workspace-topbar__lock" aria-label="Kasayı kilitle" title="Kasayı kilitle" onClick={onLock}><LockKeyhole size={15}/></button>
    <button ref={menuButton} type="button" className="workspace-menu-trigger" aria-label={menuOpen ? "Uygulama menüsünü kapat" : "Uygulama menüsünü aç"} aria-expanded={menuOpen} aria-controls="workspace-navigation" onClick={() => setMenuOpen(open => !open)}>
      {menuOpen ? <X size={20} aria-hidden="true"/> : <Menu size={22} aria-hidden="true"/>}
    </button>
    </header>

    {menuOpen && <button className="workspace-nav-scrim" type="button" aria-label="Menüyü kapat" onClick={() => { setMenuOpen(false); menuButton.current?.focus(); }}/>}
    <aside ref={menuPanel} id="workspace-navigation" className={`workspace-sidebar${menuOpen ? " workspace-sidebar--open" : ""}`} aria-label="Ana gezinme" role="dialog" aria-modal={menuOpen || undefined} aria-hidden={!menuOpen} inert={!menuOpen}>
      <div className="workspace-sidebar-head">
        <button className="workspace-brand" type="button" onClick={() => navigate("production")}>
          <span className="workspace-brand__mark">M</span>
          <span><b>Moody Studio</b><small>GÖRSEL ÇALIŞMA ALANI</small></span>
        </button>
        <button type="button" className="workspace-sidebar-dismiss" aria-label="Menüyü kapat" onClick={() => { setMenuOpen(false); menuButton.current?.focus(); }}><X size={18}/></button>
      </div>
      <div className="workspace-side-label">ÇALIŞMA ALANI</div>
      <nav className="workspace-nav" aria-label="Çalışma alanı">
        {primaryItems.map(({ id, label, Icon }) => <button key={id}
          className={`workspace-nav__item${active === id ? " is-active" : ""}`}
          type="button" aria-current={active === id ? "page" : undefined}
          onClick={() => navigate(id)}><Icon size={17} aria-hidden="true"/><span>{label}</span></button>)}
      </nav>
      <div className="workspace-side-label workspace-side-label--secondary">YÖNETİM</div>
      <nav className="workspace-nav" aria-label="Yönetim ve durum">
        {secondaryItems.map(({ id, label, Icon }) => <button key={id}
          className={`workspace-nav__item${active === id ? " is-active" : ""}`}
          type="button" aria-current={active === id ? "page" : undefined}
          onClick={() => navigate(id)}><Icon size={17} aria-hidden="true"/><span>{label}</span></button>)}
        {isAdmin && <button className={`workspace-nav__item${active === "admin" ? " is-active" : ""}`}
          type="button" aria-current={active === "admin" ? "page" : undefined}
          onClick={() => navigate("admin")}><Layers3 size={17} aria-hidden="true"/><span>Kullanıcılar</span></button>}
      </nav>
      <div className="workspace-account">
        <span className="workspace-account__avatar" aria-hidden="true">{(userName[0] || "U").toUpperCase()}</span>
        <span className="workspace-account__name" title={userName}>{userName}</span>
        <button type="button" onClick={() => { setMenuOpen(false); onLock(); }} title="Kasayı kilitle" aria-label="Kasayı kilitle"><LockKeyhole size={15}/></button>
      </div>
      <a className="workspace-legacy-link" href="/?ui=legacy">Önceki arayüz</a>
    </aside>

      <main className={`workspace-main${active === "production" ? " workspace-main--production" : ""}`}>
      <div className="workspace-content"><HeaderContext.Provider value={{ target: headerTarget, active }}><WorkspaceHeaderTarget.Provider value={active === "production" ? headerTarget : null}>{children}</WorkspaceHeaderTarget.Provider></HeaderContext.Provider></div>
    </main>
  </div>;
}
