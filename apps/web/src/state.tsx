import { setFreeOrder } from "./content/order";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, type AISettings, type Package, type Course, type Discipline, type Program, type Progress, type Section, type Topic } from "./api";

export type TopicPlace = { course: Course; discipline: Discipline; section: Section; topic: Topic; index: number };

type Ctx = {
  program: Program | null;
  pkg: Package | null;
  progress: Progress;
  modelSettings: AISettings | null;
  modelError: string | null;
  refreshModel: () => void;
  setModel: (settings: AISettings) => void;
  error: string | null;
  refreshProgress: () => Promise<void>;
  place: (topicId: string) => TopicPlace | null;
  allTopics: Topic[];
  openTerm: (id: string) => void;
  termId: string | null;
  closeTerm: () => void;
};

const AppCtx = createContext<Ctx | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [program, setProgram] = useState<Program | null>(null);
  const [progress, setProgress] = useState<Progress>({});
  const [modelSettings, setModelSettings] = useState<AISettings | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const modelRequest = useRef(0);
  const [pkg, setPkg] = useState<Package | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [termId, setTermId] = useState<string | null>(null);

  const refreshProgress = useCallback(async () => setProgress(await api.progress()), []);

  useEffect(() => {
    api.package().then((p) => {
      setFreeOrder(p.order === "free");
      setPkg(p);
      document.title = `${p.title} · Syllabus Engine`;
      // the browser's spellchecker follows the page language: Russian for a Russian course, English for an English one
      document.documentElement.lang = p.language || "ru";
    })
      .catch((e) => setError(`Не удалось открыть обучение: ${e instanceof Error ? e.message : e}. Проверьте courses/active.yaml.`));
    api.program().then(setProgram).catch(() => setError("Сервер платформы не отвечает. Запустите его командой npm run dev."));
    refreshProgress().catch(() => {});
  }, [refreshProgress]);

  const setModel = useCallback((settings: AISettings) => {
    modelRequest.current += 1;
    setModelSettings(settings);
    setModelError(null);
  }, []);
  const refreshModel = useCallback(() => {
    const request = ++modelRequest.current;
    api.modelSettings().then((settings) => {
      if (request === modelRequest.current) setModel(settings);
    }).catch((e) => {
      if (request === modelRequest.current) setModelError(e instanceof Error ? e.message : "Не удалось загрузить настройки ИИ.");
    });
  }, [setModel]);
  useEffect(() => {
    refreshModel();
    window.addEventListener("focus", refreshModel);
    const timer = window.setInterval(refreshModel, 30_000);
    return () => {
      window.removeEventListener("focus", refreshModel);
      window.clearInterval(timer);
    };
  }, [refreshModel]);

  const index = useMemo(() => {
    const m = new Map<string, TopicPlace>();
    const all: Topic[] = [];
    program?.courses.forEach((course) => course.disciplines.forEach((discipline) => discipline.sections.forEach((section) =>
      section.topics.forEach((topic, i) => { m.set(topic.id, { course, discipline, section, topic, index: i }); all.push(topic); }))));
    return { m, all };
  }, [program]);

  const value: Ctx = {
    program, pkg, progress, modelSettings, modelError, refreshModel, setModel, error, refreshProgress,
    place: (id) => index.m.get(id) ?? null,
    allTopics: index.all,
    openTerm: setTermId, termId, closeTerm: () => setTermId(null),
  };
  return <AppCtx.Provider value={value}>{children}</AppCtx.Provider>;
}

export function useApp(): Ctx {
  const v = useContext(AppCtx);
  if (!v) throw new Error("useApp outside AppProvider");
  return v;
}
