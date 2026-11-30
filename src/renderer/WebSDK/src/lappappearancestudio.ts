import type { CubismModel } from '@framework/model/cubismmodel';

const appearanceIds = ['yf', 'yfmz', 'yjys1', 'yjys2', 'zs1'] as const;
export type AppearanceId = (typeof appearanceIds)[number];
type OutfitId = 'yf' | 'yfmz';
type ToggleId = Exclude<AppearanceId, OutfitId>;
export type AppearanceStatus = 'applied' | 'already_applied' | 'rejected'
  | 'model_not_ready' | 'model_mismatch' | 'stale_turn' | 'timeout';

export interface AppearanceResult {
  status: AppearanceStatus;
  active_ids: readonly AppearanceId[];
}

type Blend = 'Add' | 'Multiply' | 'Overwrite';

interface ParameterChange {
  id: string;
  index: number;
  value: number;
  blend: Blend;
}

interface ActiveChange extends ParameterChange {
  expression: AppearanceId;
}

interface AppearanceSnapshot {
  modelKey: string;
  status: 'waiting' | 'loading' | 'ready' | 'unsupported' | 'failed';
  activeIds: readonly AppearanceId[];
  error: string | null;
  conflicts: readonly string[];
  emotionOverlap: readonly string[];
}

export const appearanceDebugEnabled = typeof window !== 'undefined'
  && new URLSearchParams(window.location.search).get('live2dAppearanceDebug') === '1';

export function getAppearanceModelKey(url?: string): string {
  if (!url) return '';

  try {
    const asset = new URL(url, window.location.href);
    return asset.origin + asset.pathname;
  } catch {
    return '';
  }
}

const listeners = new Set<() => void>();
let snapshot: AppearanceSnapshot = {
  modelKey: '',
  status: 'waiting',
  activeIds: [],
  error: null,
  conflicts: [],
  emotionOverlap: [],
};
let selection: readonly AppearanceId[] = [];
let currentModel: AppearanceModel | undefined;

function publish(update: Partial<AppearanceSnapshot>): void {
  snapshot = { ...snapshot, ...update };
  listeners.forEach((listener) => listener());
}

export function subscribeAppearance(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAppearanceSnapshot(): AppearanceSnapshot {
  return snapshot;
}

export function startAppearanceModel(url: string): AppearanceModel | undefined {
  const modelKey = getAppearanceModelKey(url);
  if (modelKey !== snapshot.modelKey) selection = [];
  const isAlexia = /\/alexia\.model3\.json$/i.test(modelKey);
  currentModel = isAlexia ? new AppearanceModel() : undefined;
  publish({
    modelKey,
    status: isAlexia ? 'loading' : 'unsupported',
    activeIds: [],
    error: null,
    conflicts: [],
    emotionOverlap: [],
  });
  return currentModel;
}

function isOutfit(id: AppearanceId): boolean {
  return id === 'yf' || id === 'yfmz';
}

export function setAppearanceOutfit(id: OutfitId | null): void {
  if (!currentModel || snapshot.status !== 'ready') return;

  const next = selection.filter((selected) => !isOutfit(selected)
    && (id === null || selected !== 'zs1'));
  currentModel.select(id ? [...next, id] : next);
}

function setAppearanceEnabled(id: ToggleId, enabled: boolean): void {
  if (!currentModel || snapshot.status !== 'ready') return;
  if (selection.includes(id) === enabled) {
    currentModel.select(selection);
    return;
  }

  const next = enabled
    ? [...selection.filter((selected) => id !== 'zs1' || !isOutfit(selected)), id]
    : selection.filter((selected) => selected !== id);
  currentModel.select(next);
}

export function toggleAppearance(id: ToggleId): void {
  setAppearanceEnabled(id, !selection.includes(id));
}

export function resetAppearance(): void {
  if (snapshot.status === 'ready') currentModel?.select([]);
}

export function applyAppearanceCommands(commands: unknown, modelUrl?: string): void {
  if (!currentModel || snapshot.status !== 'ready'
    || snapshot.modelKey !== getAppearanceModelKey(modelUrl) || !Array.isArray(commands)) return;

  for (const command of commands) {
    executeAppearanceCommand(command);
  }
}

function executeAppearanceCommand(command: unknown): AppearanceStatus {
  const before = selection;
  switch (command) {
    case 'set:outfit.pajama_hood_up': setAppearanceOutfit('yf'); break;
    case 'set:outfit.pajama_hood_down': setAppearanceOutfit('yfmz'); break;
    case 'set:eyes.right_purple': setAppearanceEnabled('yjys1', true); break;
    case 'set:eyes.left_purple': setAppearanceEnabled('yjys2', true); break;
    case 'set:pose.arms_crossed': setAppearanceEnabled('zs1', true); break;
    case 'clear:eyes.right_purple': setAppearanceEnabled('yjys1', false); break;
    case 'clear:eyes.left_purple': setAppearanceEnabled('yjys2', false); break;
    case 'clear-slot:outfit': setAppearanceOutfit(null); break;
    case 'clear-slot:eyes':
      currentModel?.select(selection.filter((id) => id !== 'yjys1' && id !== 'yjys2'));
      break;
    case 'clear-slot:pose': setAppearanceEnabled('zs1', false); break;
    case 'reset': resetAppearance(); break;
    default: return 'rejected';
  }
  if (snapshot.error) return 'rejected';
  return selection === before ? 'already_applied' : 'applied';
}

export function getRenderedAppearanceIds(): readonly AppearanceId[] {
  return currentModel?.renderedIds ?? [];
}

export async function applyAppearanceAction(
  command: string,
  modelId: string,
  modelUrl: string | undefined,
  isCurrent: () => boolean,
): Promise<AppearanceResult> {
  const result = (status: AppearanceStatus) => ({ status, active_ids: getRenderedAppearanceIds() });
  if (!isCurrent()) return result('stale_turn');
  const key = getAppearanceModelKey(modelUrl);
  if (!key) return result('model_not_ready');
  if (new URL(key).pathname !== modelId || snapshot.status === 'unsupported') {
    return result('model_mismatch');
  }
  if (!currentModel || snapshot.status !== 'ready' || snapshot.modelKey !== key) {
    return result('model_not_ready');
  }
  return currentModel.applyOnFrame(command, isCurrent);
}

interface PendingAction {
  command: string;
  isCurrent: () => boolean;
  deadline: number;
  complete: (status: AppearanceStatus) => void;
}

export class AppearanceModel {
  private readonly expressions = new Map<AppearanceId, ParameterChange[]>();
  private readonly expressionErrors = new Map<AppearanceId, string>();
  private parameterIndices?: Map<string, number>;
  private changes: ActiveChange[] = [];
  private readonly emotionInputs = new Map<number, { id: string; before: number }>();
  private readonly pendingActions = new Set<PendingAction>();
  private frameAction?: { action: PendingAction; status: AppearanceStatus };
  public renderedIds: readonly AppearanceId[] = [];

  public applyOnFrame(command: string, isCurrent: () => boolean): Promise<AppearanceResult> {
    return new Promise((resolve) => {
      const deadline = Date.now() + 1000;
      let timer: ReturnType<typeof setTimeout>;
      const action: PendingAction = {
        command,
        isCurrent,
        deadline,
        complete: (status) => {
          clearTimeout(timer);
          this.pendingActions.delete(action);
          if (this.frameAction?.action === action) this.frameAction = undefined;
          resolve({ status, active_ids: getRenderedAppearanceIds() });
        },
      };
      this.pendingActions.add(action);
      timer = setTimeout(() => action.complete(
        !isCurrent() ? 'stale_turn' : this !== currentModel ? 'model_not_ready' : 'timeout',
      ), 1000);
    });
  }

  public confirmFrame(): void {
    if (this !== currentModel) return;
    this.renderedIds = selection;
    this.frameAction?.action.complete(this.frameAction.status);
    this.frameAction = undefined;
  }

  public registerExpression(name: string, buffer: ArrayBuffer, model: CubismModel): void {
    const id = appearanceIds.find((candidate) => candidate === name);
    if (!id || this !== currentModel) return;

    try {
      if (!buffer.byteLength) throw new Error('EXP3 file is empty or unavailable');
      const data: unknown = JSON.parse(new TextDecoder().decode(buffer));
      if (!data || typeof data !== 'object' || !('Parameters' in data)
        || !Array.isArray(data.Parameters)) {
        throw new Error('EXP3 Parameters are missing');
      }

      if (!this.parameterIndices) {
        this.parameterIndices = new Map();
        for (let index = 0; index < model.getParameterCount(); index++) {
          this.parameterIndices.set(model.getParameterId(index).getString().s, index);
        }
      }

      const changes: ParameterChange[] = [];
      const parameters: unknown[] = data.Parameters;
      for (const parameter of parameters) {
        if (!parameter || typeof parameter !== 'object') continue;
        const { Id, Value, Blend: blend = 'Add' } = parameter as Record<string, unknown>;
        if (typeof Id !== 'string' || typeof Value !== 'number' || !Number.isFinite(Value)
          || (blend !== 'Add' && blend !== 'Multiply' && blend !== 'Overwrite')) continue;

        const index = this.parameterIndices.get(Id);
        if (index === undefined || (blend === 'Add' && Value === 0)
          || (blend === 'Multiply' && Value === 1)) continue;

        changes.push({ id: Id, index, value: Value, blend });
      }

      if (!changes.length) throw new Error('no effective model parameters');
      this.expressions.set(id, changes);
      this.expressionErrors.delete(id);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.expressions.delete(id);
      this.expressionErrors.set(id, message);
    }
  }

  public fail(message: string): void {
    if (this === currentModel) publish({ status: 'failed', error: message });
  }

  public ready(): void {
    if (this !== currentModel) return;

    const available = selection.filter((id) => this.expressions.has(id));
    const unavailable = selection.filter((id) => !this.expressions.has(id));
    this.select(available, unavailable.map((id) => this.expressionError(id)).join(' / '));
  }

  private expressionError(id: AppearanceId): string {
    return `${id}: ${this.expressionErrors.get(id) ?? 'expression is not registered'}`;
  }

  public select(ids: readonly AppearanceId[], error = ''): void {
    const missing = ids.find((id) => !this.expressions.has(id));
    if (missing) {
      publish({ error: this.expressionError(missing) });
      return;
    }

    // Use the same blend order regardless of which toggle was clicked first.
    const next = appearanceIds.filter((id) => ids.includes(id));
    if (snapshot.status === 'ready' && next.length === selection.length
      && next.every((id, index) => id === selection[index])) {
      if (snapshot.error !== (error || null)) publish({ error: error || null });
      return;
    }
    selection = next;
    this.changes = [];
    this.emotionInputs.clear();
    const conflicts = new Set<string>();
    const byIndex = new Map<number, ActiveChange[]>();

    for (const expression of selection) {
      for (const change of this.expressions.get(expression) ?? []) {
        let previous = byIndex.get(change.index);
        if (!previous) {
          previous = [];
          byIndex.set(change.index, previous);
          this.emotionInputs.set(change.index, { id: change.id, before: 0 });
        }
        for (const other of previous) {
          if (other.expression !== expression && !(other.blend === 'Overwrite'
            && change.blend === 'Overwrite' && other.value === change.value)) {
            conflicts.add(`${change.id} (${other.expression} / ${expression})`);
          }
        }
        const active = { ...change, expression };
        previous.push(active);
        this.changes.push(active);
      }
    }

    publish({
      status: 'ready',
      activeIds: selection,
      error: error || null,
      conflicts: [...conflicts],
      emotionOverlap: [],
    });
  }

  public beforeEmotion(model: CubismModel): void {
    if (this !== currentModel) return;
    for (const [index, input] of this.emotionInputs) {
      input.before = model.getParameterValueByIndex(index);
    }
  }

  public afterEmotion(model: CubismModel): void {
    if (this !== currentModel || !this.emotionInputs.size) return;

    const overlap: string[] = [];
    for (const [index, input] of this.emotionInputs) {
      if (model.getParameterValueByIndex(index) !== input.before) overlap.push(input.id);
    }
    if (overlap.length !== snapshot.emotionOverlap.length
      || overlap.some((id, index) => id !== snapshot.emotionOverlap[index])) {
      publish({ emotionOverlap: overlap });
    }
  }

  public apply(model: CubismModel): void {
    if (this !== currentModel) return;
    if (!this.frameAction) {
      const action: PendingAction | undefined = this.pendingActions.values().next().value;
      if (action) {
        this.pendingActions.delete(action);
        if (!action.isCurrent()) action.complete('stale_turn');
        else if (snapshot.status !== 'ready') action.complete('model_not_ready');
        else if (Date.now() >= action.deadline) action.complete('timeout');
        else {
          const status = executeAppearanceCommand(action.command);
          this.frameAction = {
            action,
            status: status === 'already_applied' && this.renderedIds !== selection ? 'applied' : status,
          };
        }
      }
    }
    for (const { index, value, blend } of this.changes) {
      switch (blend) {
        case 'Add': model.addParameterValueByIndex(index, value); break;
        case 'Multiply': model.multiplyParameterValueByIndex(index, value); break;
        case 'Overwrite': model.setParameterValueByIndex(index, value); break;
      }
    }
  }
}
