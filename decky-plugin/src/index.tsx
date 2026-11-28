import {
  ButtonItem,
  DropdownItem,
  Field,
  PanelSection,
  PanelSectionRow,
  Spinner,
  TextField,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { FaExchangeAlt } from "react-icons/fa";

type Result<T> = T & { ok: boolean; error?: string };

interface Settings { host: string; port: number; token: string }
interface Game {
  key: string; deckId: string | null; pcId: string | null; name: string; pcName: string | null;
  link: "manual" | "appid" | "nombre" | null; onDeck: boolean; onPc: boolean; shortcut: boolean; hasPrefix: boolean;
}
interface Preview {
  name: string; source: string; steamCloud: boolean; patterns: string[];
  totalSize: number; count: number; locations: string[];
  conflicts?: number; targets?: string[]; canTransfer: boolean; blocker?: string;
  pcNewest: number | null; deckNewest: number | null; deckCount: number; deckSize: number;
  pcConflicts: number; canUpload: boolean; uploadBlocker?: string;
}
interface TransferRes {
  written: number; overwritten: number; backup: string; name: string;
  verified?: number; verifyFailed?: string[];
}
interface VerifyRes {
  identical: number; match: boolean;
  different: string[]; onlyPc: string[]; onlyDeck: string[];
  differentCount: number; onlyPcCount: number; onlyDeckCount: number;
}

const PLUGIN_VERSION = "0.3.0";

const getSettings = callable<[], Settings>("get_settings");
const setSettings = callable<[host: string, port: number, token: string], boolean>("set_settings");
const testConnection = callable<[], Result<{ host: string; version: string }>>("test_connection");
const listGames = callable<[], Result<{ games: Game[]; pcError: string | null }>>("list_games");
const preview = callable<[deckId: string, pcId: string], Result<Preview>>("preview");
const transfer = callable<[deckId: string, pcId: string], Result<TransferRes>>("transfer");
const upload = callable<[deckId: string, pcId: string], Result<TransferRes>>("upload");
const verify = callable<[deckId: string, pcId: string], Result<VerifyRes>>("verify");
const setLink = callable<[deckId: string, pcId: string], Result<{}>>("set_link");
const listBackups = callable<[deckId: string], Result<{ backups: string[] }>>("list_backups");
const listPcBackups = callable<[pcId: string], Result<{ backups: string[] }>>("list_pc_backups");
const restorePcBackup = callable<[pcId: string, name: string], Result<{ restored: number; removed: number }>>("restore_pc_backup");
const restoreBackup = callable<[deckId: string, name: string], Result<{ restored: number; removed: number }>>("restore_backup");

const fmtSize = (b: number) =>
  b > 1 << 20 ? `${(b / (1 << 20)).toFixed(1)} MB` : b > 1024 ? `${(b / 1024).toFixed(0)} KB` : `${b} B`;
const fmtDate = (t: number | null) =>
  t ? new Date(t * 1000).toLocaleString(undefined, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
const fmtStamp = (b: string) => b.replace(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2}).*$/, "$3/$2 $4:$5");
const toast = (body: string) => toaster.toast({ title: "PC Saves to Deck", body });

const verifiedText = (r: TransferRes) => {
  if (r.verified === undefined) return "";
  if (r.verifyFailed && r.verifyFailed.length) return ` · ⚠ ${r.verifyFailed.length} no coinciden tras copiar`;
  return ` · verificados ${r.verified}/${r.written} ✔`;
};

function verifyText(v: VerifyRes) {
  if (v.match) return `✔ Idénticos: los ${v.identical} archivos coinciden en el PC y la Deck.`;
  const parts = [`${v.identical} idénticos`];
  if (v.differentCount) parts.push(`${v.differentCount} distintos (${v.different.join(", ")}${v.differentCount > v.different.length ? "…" : ""})`);
  if (v.onlyPcCount) parts.push(`${v.onlyPcCount} solo en el PC (${v.onlyPc.join(", ")}${v.onlyPcCount > v.onlyPc.length ? "…" : ""})`);
  if (v.onlyDeckCount) parts.push(`${v.onlyDeckCount} solo en la Deck (${v.onlyDeck.join(", ")}${v.onlyDeckCount > v.onlyDeck.length ? "…" : ""})`);
  return "⚠ " + parts.join(" · ");
}

// El panel de acceso rápido desmonta y vuelve a montar el contenido del plugin
// (por ejemplo al cerrar el desplegable). Guardamos el estado fuera del componente
// para no perder el juego elegido ni la vista previa.
const store: Record<string, unknown> = {};
function usePersistent<T>(key: string, initial: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(key in store ? (store[key] as T) : initial);
  const set = (v: T) => {
    store[key] = v;
    setValue(v);
  };
  return [value, set];
}

function ConnectionSection({ onSaved }: { onSaved: () => void }) {
  const [s, setS] = useState<Settings>({ host: "", port: 8765, token: "" });
  const [status, setStatus] = useState<string>("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { getSettings().then(setS); }, []);

  const save = async () => {
    setBusy(true);
    await setSettings(s.host, Number(s.port) || 8765, s.token);
    const r = await testConnection();
    setStatus(r.ok ? `Conectado a ${r.host}` : r.error ?? "Error");
    setBusy(false);
    if (r.ok) onSaved();
  };

  return (
    <PanelSection title={`PC · plugin v${PLUGIN_VERSION}`}>
      <PanelSectionRow>
        <TextField label="IP del PC" value={s.host} onChange={(e) => setS({ ...s, host: e.target.value })} />
      </PanelSectionRow>
      <PanelSectionRow>
        <TextField label="Puerto" value={String(s.port)} mustBeNumeric
          onChange={(e) => setS({ ...s, port: Number(e.target.value) })} />
      </PanelSectionRow>
      <PanelSectionRow>
        <TextField label="Código de emparejamiento" value={s.token}
          onChange={(e) => setS({ ...s, token: e.target.value.toUpperCase() })} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={save} disabled={busy}>
          {busy ? "Conectando…" : "Guardar y probar"}
        </ButtonItem>
      </PanelSectionRow>
      {status && <PanelSectionRow><Field label={status} /></PanelSectionRow>}
    </PanelSection>
  );
}

function GameSection({ reloadKey }: { reloadKey: number }) {
  const [games, setGames] = usePersistent<Game[]>("games", []);
  const [gamesError, setGamesError] = usePersistent<string | null>("gamesError", null);
  const [selKey, setSelKey] = usePersistent<string | null>("selKey", null);
  const [info, setInfo] = usePersistent<Result<Preview> | null>("info", null);
  const [backups, setBackups] = usePersistent<string[]>("backups", []);
  const [pcBackups, setPcBackups] = usePersistent<string[]>("pcBackups", []);
  const [lastResult, setLastResult] = usePersistent<string | null>("lastResult", null);
  const [verifyResult, setVerifyResult] = usePersistent<string | null>("verifyResult", null);
  const [loadedKey, setLoadedKey] = usePersistent<number>("loadedKey", -1);
  const [busy, setBusy] = useState<string | null>(null);
  const [armed, setArmed] = useState<string | null>(null);

  const game = games.find((g) => g.key === selKey) || null;
  const deckId = game?.deckId || "";
  const pcId = game?.pcId || "";

  const loadGames = async (): Promise<Game[]> => {
    setBusy("games");
    let list: Game[] = [];
    try {
      const r = await listGames();
      list = r.ok ? r.games : [];
      setGamesError(r.ok ? r.pcError : r.error ?? null);
    } catch (e) {
      setGamesError(`El plugin no respondió (${e}). Reinicia la Deck tras instalar el ZIP.`);
    }
    setGames(list);
    setBusy(null);
    return list;
  };

  const select = async (key: string, list: Game[] = games) => {
    const g = list.find((x) => x.key === key);
    setSelKey(key);
    setInfo(null);
    setLastResult(null);
    setVerifyResult(null);
    setArmed(null);
    if (!g || !g.pcId) {
      setBackups([]);
      setPcBackups([]);
      if (g && g.deckId) {
        const b = await listBackups(g.deckId).catch(() => null);
        setBackups(b && b.ok ? b.backups : []);
      }
      return;
    }
    setBusy("preview");
    try {
      const [p, b, pb] = await Promise.all([
        preview(g.deckId || "", g.pcId), listBackups(g.deckId || ""), listPcBackups(g.pcId),
      ]);
      setInfo(p);
      setBackups(b.ok ? b.backups : []);
      setPcBackups(pb.ok ? pb.backups : []);
    } catch (e) {
      setInfo({ ok: false, error: `El plugin no respondió (${e}). Reinicia la Deck tras instalar el ZIP.` } as Result<Preview>);
    }
    setBusy(null);
  };

  useEffect(() => {
    if (loadedKey !== reloadKey || games.length === 0) {
      setLoadedKey(reloadKey);
      loadGames();
    }
  }, [reloadKey]);

  const arm = (key: string) => {
    setArmed(key);
    setTimeout(() => setArmed((cur) => (cur === key ? null : cur)), 8000);
  };

  const run = async (kind: string, fn: () => Promise<Result<any>>, okMsg: (r: any) => string) => {
    if (!game) return;
    const key = game.key;
    setArmed(null);
    setBusy(kind);
    let r: Result<any>;
    try {
      r = await fn();
    } catch (e) {
      r = { ok: false, error: `El plugin no respondió (${e}). ¿Reiniciaste la Deck tras instalar el ZIP?` };
    }
    setBusy(null);
    const msg = r.ok ? okMsg(r) : `✘ ${r.error ?? "Error"}`;
    toast(msg);
    if (r.ok) await select(key);
    setLastResult(msg);
  };

  const doTransfer = () => {
    if (armed !== "transfer") return arm("transfer");
    run("transfer", () => transfer(deckId, pcId),
      (r: TransferRes) => `✔ PC → Deck: ${r.written} archivos copiados (${r.overwritten} reemplazados)${verifiedText(r)}`);
  };
  const doUpload = () => {
    if (armed !== "upload") return arm("upload");
    run("upload", () => upload(deckId, pcId),
      (r: TransferRes) => `✔ Deck → PC: ${r.written} archivos enviados (${r.overwritten} reemplazados)${verifiedText(r)}`);
  };
  const doRestore = (name: string, where: "deck" | "pc") => {
    const key = `restore:${where}:${name}`;
    if (armed !== key) return arm(key);
    const place = where === "deck" ? "la Deck" : "el PC";
    run("restore", () => (where === "deck" ? restoreBackup(deckId, name) : restorePcBackup(pcId, name)),
      (r: { restored: number; removed: number }) => `✔ Deshecho en ${place}: ${r.restored} restaurados, ${r.removed} eliminados`);
  };
  const doVerify = async () => {
    if (!game) return;
    setBusy("verify");
    setVerifyResult(null);
    let text: string;
    try {
      const r = await verify(deckId, pcId);
      text = r.ok ? verifyText(r) : `✘ ${r.error ?? "Error"}`;
    } catch (e) {
      text = `✘ El plugin no respondió (${e})`;
    }
    setBusy(null);
    setVerifyResult(text);
    toast(text.length > 90 ? text.slice(0, 88) + "…" : text);
  };
  const doLink = async (target: string) => {
    if (!game?.deckId) return;
    const key = game.key;
    await setLink(game.deckId, target === "none" ? "" : target);
    const list = await loadGames();
    await select(key, list);
  };

  const options = games.map((g) => ({
    data: g.key,
    label: `${g.name}${g.shortcut ? " ⧉" : ""}${!g.onPc ? " (no en PC)" : ""}${!g.onDeck ? " (no en Deck)" : ""}`,
  }));
  // Juegos del PC que se pueden vincular con un acceso directo de la Deck
  const linkOptions = [
    { data: "none", label: "— Sin vincular —" },
    ...games.filter((g) => g.pcId && (!g.onDeck || g.key === selKey))
      .sort((a, b) => Number(b.shortcut) - Number(a.shortcut))
      .map((g) => ({ data: g.pcId as string, label: `${g.pcName || g.name}${g.shortcut ? " ⧉" : ""}` })),
  ];

  const transferWarning = info?.ok ? (
    `Se copiarán ${info.count} archivos (${fmtSize(info.totalSize)}) del PC a la Deck.` +
    (info.pcNewest && info.deckNewest && info.pcNewest < info.deckNewest ? " ⚠ Los de la Deck son MÁS RECIENTES." : "") +
    (info.conflicts ? ` Se sobrescriben ${info.conflicts} (con copia de seguridad).` : "") +
    (info.steamCloud ? " Steam Cloud: si avisa de conflicto, elige la versión local." : "") +
    " Cierra el juego."
  ) : "";
  const uploadWarning = info?.ok ? (
    `Se enviarán ${info.deckCount} archivos (${fmtSize(info.deckSize)}) al PC.` +
    (info.pcNewest && info.deckNewest && info.deckNewest < info.pcNewest ? " ⚠ Los del PC son MÁS RECIENTES." : "") +
    (info.pcConflicts ? ` Se sobrescriben ${info.pcConflicts} en el PC (con copia de seguridad).` : "") +
    " Cierra el juego en el PC."
  ) : "";

  return (
    <PanelSection title="Juego">
      {gamesError && <PanelSectionRow><Field label="Aviso" description={gamesError} /></PanelSectionRow>}
      <PanelSectionRow>
        <DropdownItem label="Juego" strDefaultLabel={busy === "games" ? "Cargando…" : "Elige un juego"}
          rgOptions={options} selectedOption={selKey} onChange={(o) => select(o.data as string)} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={() => loadGames()} disabled={busy !== null}>Recargar lista</ButtonItem>
      </PanelSectionRow>

      {game?.shortcut && game.onDeck && (
        <>
          <PanelSectionRow>
            <Field label="Acceso directo (no-Steam)" description={
              game.pcId
                ? `Vinculado con «${game.pcName}» del PC${game.link === "nombre" ? " (mismo nombre)" : game.link === "manual" ? " (elegido por ti)" : ""}.`
                : "No se encontró en el PC un juego con el mismo nombre. Vincúlalo con uno:"
            } />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem label="Juego del PC" rgOptions={linkOptions} selectedOption={game.pcId || "none"}
              onChange={(o) => doLink(o.data as string)} />
          </PanelSectionRow>
        </>
      )}

      {busy !== null && busy !== "games" && <PanelSectionRow><Spinner style={{ height: 32 }} /></PanelSectionRow>}
      {lastResult && <PanelSectionRow><Field label="Última operación" description={lastResult} /></PanelSectionRow>}

      {info && !info.ok && <PanelSectionRow><Field label="Error" description={info.error} /></PanelSectionRow>}

      {info?.ok && (
        <>
          <PanelSectionRow>
            <Field label="En el PC" description={`${info.count} archivos · ${fmtSize(info.totalSize)} · ${fmtDate(info.pcNewest)}`} />
          </PanelSectionRow>
          <PanelSectionRow>
            <Field label="En la Deck" description={`${info.deckCount} archivos · ${fmtSize(info.deckSize)} · ${fmtDate(info.deckNewest)}`} />
          </PanelSectionRow>
          <PanelSectionRow>
            <Field label="Fuente" description={`${info.source}\n${info.patterns.join("\n")}`} />
          </PanelSectionRow>

          <PanelSectionRow>
            <ButtonItem layout="below" onClick={doVerify} disabled={busy !== null || !game?.deckId}>
              {busy === "verify" ? "Comparando…" : "Verificar que coinciden"}
            </ButtonItem>
          </PanelSectionRow>
          {verifyResult && <PanelSectionRow><Field label="Verificación (SHA-256)" description={verifyResult} /></PanelSectionRow>}

          {info.blocker && <PanelSectionRow><Field label="PC → Deck no disponible" description={info.blocker} /></PanelSectionRow>}
          {info.targets && info.targets.length > 0 && (
            <PanelSectionRow><Field label="Destino en la Deck" description={info.targets.join("\n")} /></PanelSectionRow>
          )}
          {armed === "transfer" && <PanelSectionRow><Field label="¿Confirmar PC → Deck?" description={transferWarning} /></PanelSectionRow>}
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={doTransfer} disabled={!info.canTransfer || busy !== null}>
              {busy === "transfer" ? "Copiando…" : armed === "transfer" ? "✔ Pulsa otra vez para copiar" : "PC → Deck"}
            </ButtonItem>
          </PanelSectionRow>

          {info.uploadBlocker && <PanelSectionRow><Field label="Deck → PC no disponible" description={info.uploadBlocker} /></PanelSectionRow>}
          {armed === "upload" && <PanelSectionRow><Field label="¿Confirmar Deck → PC?" description={uploadWarning} /></PanelSectionRow>}
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={doUpload} disabled={!info.canUpload || busy !== null}>
              {busy === "upload" ? "Enviando…" : armed === "upload" ? "✔ Pulsa otra vez para enviar" : "Deck → PC"}
            </ButtonItem>
          </PanelSectionRow>
        </>
      )}

      {backups.slice(0, 2).map((b) => (
        <PanelSectionRow key={"d" + b}>
          <ButtonItem layout="below" onClick={() => doRestore(b, "deck")} disabled={busy !== null}>
            {armed === `restore:deck:${b}` ? "✔ Pulsa otra vez para deshacer" : `Deshacer en Deck (${fmtStamp(b)})`}
          </ButtonItem>
        </PanelSectionRow>
      ))}
      {pcBackups.slice(0, 2).map((b) => (
        <PanelSectionRow key={"p" + b}>
          <ButtonItem layout="below" onClick={() => doRestore(b, "pc")} disabled={busy !== null}>
            {armed === `restore:pc:${b}` ? "✔ Pulsa otra vez para deshacer" : `Deshacer en PC (${fmtStamp(b)})`}
          </ButtonItem>
        </PanelSectionRow>
      ))}
    </PanelSection>
  );
}

function Content() {
  const [reloadKey, setReloadKey] = useState(0);
  return (
    <>
      <ConnectionSection onSaved={() => setReloadKey((k) => k + 1)} />
      <GameSection reloadKey={reloadKey} />
    </>
  );
}

export default definePlugin(() => ({
  name: "PC Saves to Deck",
  titleView: <div className={staticClasses.Title}>PC Saves to Deck</div>,
  content: <Content />,
  icon: <FaExchangeAlt />,
  onDismount() {},
}));
