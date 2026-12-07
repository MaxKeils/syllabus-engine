import { Braces, KeyRound, LoaderCircle, Terminal } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api, type AIProvider, type AISettings, type LimitWindow } from "../api";
import { useApp } from "../state";

const providers = [
  { id: "claude", name: "Claude", detail: "Локальный Claude Code", icon: Terminal },
  { id: "codex", name: "Codex", detail: "Локальный Codex CLI", icon: Braces },
  { id: "api", name: "Другой провайдер", detail: "OpenAI-совместимый API", icon: KeyRound },
] as const;

function origin(value: string) {
  try { return new URL(value).origin; } catch { return null; }
}

function Limit({ name, value }: { name: string; value: LimitWindow | null }) {
  if (!value) return null;
  const percent = Math.round(value.used * 100);
  return <label className="ai-limit">
    <span>{name} <strong>{percent}%</strong></span>
    <meter min={0} max={100} value={percent} />
    {value.resets_at ? <small>Сброс {new Date(value.resets_at * 1000).toLocaleString("ru-RU")}</small> : null}
  </label>;
}

function ModelForm({ saved }: { saved: AISettings }) {
  const { setModel, refreshModel } = useApp();
  const [provider, setProvider] = useState<AIProvider>(saved.provider);
  const [baseUrl, setBaseUrl] = useState(saved.base_url);
  const [model, setModelName] = useState(saved.model);
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [pending, setPending] = useState<"save" | "test" | "limits" | null>(null);
  const [notice, setNotice] = useState<{ text: string; error?: boolean } | null>(null);
  const selected = providers.find((item) => item.id === provider)!;
  const savedKeyHere = saved.has_api_key && origin(baseUrl) === origin(saved.base_url);
  const dirty = provider !== saved.provider || (provider === "api" && (
    baseUrl.trim().replace(/\/+$/, "") !== saved.base_url || model.trim() !== saved.model || !!key.trim() || removeKey
  ));
  const limits = saved.claude?.limits;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPending("save");
    setNotice(null);
    try {
      const settings = await api.saveModelSettings(provider === "api" ? {
        provider, base_url: baseUrl.trim(), model: model.trim(),
        api_key: key.trim() || (removeKey ? "" : undefined),
      } : { provider });
      setModel(settings);
      setBaseUrl(settings.base_url);
      setModelName(settings.model);
      setKey("");
      setRemoveKey(false);
      setNotice({ text: "Настройки сохранены." });
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "Не удалось сохранить настройки.", error: true });
    } finally {
      setPending(null);
    }
  }

  async function checkConnection() {
    setPending("test");
    setNotice(null);
    try {
      await api.testModel();
      setNotice({ text: "Модель ответила. ИИ-преподаватель готов проверять ответы." });
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "Не удалось проверить подключение.", error: true });
    } finally {
      refreshModel();
      setPending(null);
    }
  }

  async function refreshLimits() {
    setPending("limits");
    setNotice(null);
    try {
      const claude = await api.refreshLimits();
      setModel({ ...saved, claude });
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "Не удалось обновить лимиты.", error: true });
    } finally {
      setPending(null);
    }
  }

  return (
    <form className="ai-form" onSubmit={save}>
      <fieldset className="ai-options" disabled={pending !== null}>
        <legend>Провайдер</legend>
        {providers.map(({ id, icon: Icon, name, detail }) => (
          <label key={id} className={"ai-option" + (id === provider ? " current" : "")}>
            <input type="radio" name="provider" checked={id === provider}
              onChange={() => { setProvider(id); setNotice(null); }} />
            <Icon size={19} aria-hidden="true" />
            <span><strong>{name}</strong><small>{detail}</small></span>
          </label>
        ))}
      </fieldset>
      <div className="ai-config">
        <div className="ai-config-heading">
          <h2>{selected.name}</h2>
          {saved.provider === provider ? <span className="chip green">Выбрана</span> : null}
        </div>
        {provider === "api" ? (
          <fieldset className="ai-fields" disabled={pending !== null}>
            <label>Адрес API
              <input type="url" required value={baseUrl} placeholder="https://api.example.com/v1" maxLength={1000}
                spellCheck={false} onChange={(event) => { setBaseUrl(event.target.value); setRemoveKey(false); setNotice(null); }} />
            </label>
            <label>Идентификатор модели
              <input required value={model} placeholder="Имя модели у провайдера" maxLength={250}
                spellCheck={false} onChange={(event) => { setModelName(event.target.value); setNotice(null); }} />
            </label>
            <label>API-ключ
              <input type="password" autoComplete="new-password" value={key} maxLength={4096}
                placeholder={savedKeyHere && !removeKey ? "Ключ сохранён" : "Ключ от провайдера"}
                onChange={(event) => { setKey(event.target.value); setRemoveKey(false); setNotice(null); }} />
            </label>
            {savedKeyHere && !key.trim() ? <label className="ai-remove">
              <input type="checkbox" checked={removeKey} onChange={(event) => { setRemoveKey(event.target.checked); setNotice(null); }} />
              Удалить сохранённый ключ
            </label> : null}
            <p>Укажите базовый адрес OpenAI-совместимого API и точное имя модели. Для локального сервера ключ можно пропустить.</p>
          </fieldset>
        ) : (
          <div className="ai-cli">
            <p>{saved.available[provider]
              ? "CLI найден. Проверьте подключение, чтобы убедиться, что вход выполнен."
              : "CLI не найден. Установите его и войдите в аккаунт."}</p>
            <p>Команда для входа <code>{provider === "claude" ? "claude auth login" : "codex login"}</code></p>
            <a href={provider === "claude" ? "https://code.claude.com/docs/en/setup" : "https://developers.openai.com/codex/cli"}
              target="_blank" rel="noreferrer">Инструкция по установке</a>
            {provider === "claude" && saved.provider === "claude" && saved.available.claude ? (
              <section className="ai-limits" aria-label="Лимиты Claude">
                <Limit name="Лимит на 5 часов" value={limits?.five_hour ?? null} />
                <Limit name="Лимит на неделю" value={limits?.seven_day ?? null} />
                <button type="button" className="ai-text-button" disabled={pending !== null} onClick={refreshLimits}>
                  {pending === "limits" ? "Обновляем лимиты…" : "Обновить лимиты Claude"}
                </button>
              </section>
            ) : null}
          </div>
        )}
        <div className="ai-actions">
          <button type="submit" className="btn" disabled={!dirty || pending !== null}>
            {pending === "save" ? <LoaderCircle size={16} className="spin" aria-hidden="true" /> : null}
            Сохранить
          </button>
          <button type="button" className="btn soft" disabled={dirty || !saved.ready || pending !== null} onClick={checkConnection}>
            {pending === "test" ? <LoaderCircle size={16} className="spin" aria-hidden="true" /> : null}
            Проверить подключение
          </button>
        </div>
        {notice ? <p className={notice.error ? "ai-notice error" : "ai-notice"} role={notice.error ? "alert" : "status"}>{notice.text}</p> : null}
      </div>
    </form>
  );
}

export function AISettingsPage() {
  const { modelSettings, modelError, refreshModel } = useApp();
  return (
    <main className="wrap ai-page">
      <h1>ИИ-модель</h1>
      <p className="ai-lead">Выбранная модель проверяет развёрнутые ответы во всех курсах.</p>
      {modelSettings ? <ModelForm saved={modelSettings} /> : modelError ? (
        <div className="ai-notice error" role="alert">{modelError} <button className="ai-text-button" onClick={refreshModel}>Повторить</button></div>
      ) : <p role="status">Загружаем настройки…</p>}
    </main>
  );
}
