/* eslint-disable no-promise-executor-return */
type Task = () => Promise<void>;

/**
 * Runs async tasks strictly one at a time, with a pause between tasks.
 *
 * clearQueue() starts a new "generation": a task from an older generation that
 * is still settling is ignored when it finishes, so it can never reset the
 * running flag or start the next task while a newer task is running.
 */
export class TaskQueue {
  private queue: Task[] = [];

  private running = false;

  private generation = 0;

  private idleWaiters: Array<() => void> = [];

  constructor(private readonly taskIntervalMs = 3000) {}

  addTask(task: Task): void {
    this.queue.push(task);
    void this.runNextTask();
  }

  clearQueue(): void {
    this.queue = [];
    this.generation += 1;
    this.running = false;
    this.notifyIfIdle();
  }

  hasTask(): boolean {
    return this.queue.length > 0 || this.running;
  }

  /** Resolves once the queue is empty and no task is running. */
  waitForCompletion(): Promise<void> {
    if (!this.hasTask()) return Promise.resolve();
    return new Promise((resolve) => this.idleWaiters.push(resolve));
  }

  private async runNextTask(): Promise<void> {
    if (this.running) return;

    const task = this.queue.shift();
    if (!task) {
      this.notifyIfIdle();
      return;
    }

    this.running = true;
    const { generation } = this;

    try {
      await task();
      if (this.taskIntervalMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, this.taskIntervalMs));
      }
    } catch (error) {
      console.error('Task Queue Error', error);
    }

    // The queue was cleared while this task ran; a newer generation owns it now.
    if (generation !== this.generation) return;

    this.running = false;
    void this.runNextTask();
  }

  private notifyIfIdle(): void {
    if (this.hasTask() || this.idleWaiters.length === 0) return;
    const waiters = this.idleWaiters;
    this.idleWaiters = [];
    waiters.forEach((resolve) => resolve());
  }
}

export const audioTaskQueue = new TaskQueue(20);
