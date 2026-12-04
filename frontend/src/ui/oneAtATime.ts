/** 一次只问一个：前一个问题还没回来时，新的问题先存着（只留最新的一个），前一个回来后再问它。
 * 拖动、瞄准时每动一下都要问服务器；服务器答得比问得慢时，问题不会越积越多（画面越来越跟不上）。
 * 每个回答都交给 onAnswer（按问的顺序，一个比一个新）；drop() 之后，还在路上的回答和存着的问题都不要了。 */
export class OneAtATime<T> {
  private busy = false;
  private next: (() => Promise<T>) | null = null;
  private gen = 0;

  constructor(private readonly onAnswer: (value: T) => void) {}

  ask(run: () => Promise<T>): void {
    if (this.busy) this.next = run;
    else this.start(run);
  }

  drop(): void {
    this.gen += 1;
    this.next = null;
  }

  private start(run: () => Promise<T>): void {
    this.busy = true;
    const gen = this.gen;
    void run()
      .then(
        (v) => {
          if (gen === this.gen) this.onAnswer(v);
        },
        () => undefined,
      )
      .finally(() => {
        this.busy = false;
        const n = this.next;
        this.next = null;
        if (n) this.start(n);
      });
  }
}
