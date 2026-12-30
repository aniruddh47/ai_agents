import { mkdir, readFile, rename, rm, stat, writeFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

export type RuntimeLifecycle = "starting" | "healthy" | "degraded" | "reconnecting" | "stopping";
export type AgentExecutionEngine = "legacy" | "agent_loop";

export interface RuntimeIdentity {
  installationDirectory: string;
  pythonPath: string;
  offlineMode: boolean;
  protocolVersion: string;
  agentExecutionEngine: AgentExecutionEngine;
}

export interface RuntimeLease {
  leaseId: string;
  ownerPid: number;
  ownerType: "vscode-extension" | "startup-script" | "test";
  acquiredAt: string;
  lastHeartbeat: string;
  expiresAt: string;
}

export interface RuntimeRecord extends RuntimeIdentity {
  runtimeId: string;
  ownerPid: number;
  ownerType: RuntimeLease["ownerType"];
  backendPid?: number;
  servingPid?: number;
  backendStartedAt?: string;
  port: number;
  url: string;
  backendVersion?: string;
  createdAt: string;
  startupAt: string;
  lastHeartbeat: string;
  lifecycleState: RuntimeLifecycle;
  restartCount: number;
  lastShutdownReason?: string;
  leases: Record<string, RuntimeLease>;
}

interface RegistryDocument {
  version: 1;
  runtimes: RuntimeRecord[];
}

export interface RuntimeClaim {
  record: RuntimeRecord;
  leaseId: string;
  reused: boolean;
}

export interface RuntimeRelease {
  record?: RuntimeRecord;
  lastLease: boolean;
}

type Log = (message: string) => void;

function now(): string { return new Date().toISOString(); }

function processAlive(pid: number | undefined): boolean {
  if (!pid || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function compatible(record: RuntimeRecord, identity: RuntimeIdentity): boolean {
  return record.installationDirectory.toLowerCase() === identity.installationDirectory.toLowerCase()
    && record.pythonPath.toLowerCase() === identity.pythonPath.toLowerCase()
    && record.offlineMode === identity.offlineMode
    && record.protocolVersion === identity.protocolVersion
    && record.agentExecutionEngine === identity.agentExecutionEngine;
}

export class BackendRuntimeRegistry {
  private readonly lockPath: string;
  private readonly log: Log;
  private readonly leaseTtlMs: number;

  public constructor(private readonly filePath: string, log: Log = () => {}, leaseTtlMs = 30_000) {
    this.lockPath = `${filePath}.lock`;
    this.log = log;
    this.leaseTtlMs = Math.max(5_000, leaseTtlMs);
  }

  public get path(): string { return this.filePath; }

  public async claim(identity: RuntimeIdentity, ownerType: RuntimeLease["ownerType"] = "vscode-extension"): Promise<RuntimeClaim> {
    return this.withLock(async () => {
      const document = await this.read();
      // Drop only records that are provably stale. Active compatible or
      // incompatible runtimes remain visible so callers can avoid adoption.
      document.runtimes = document.runtimes.filter((item) => this.usable(item));
      const current = document.runtimes.find((item) => compatible(item, identity) && this.usable(item));
      const leaseId = randomUUID();
      const timestamp = now();
      if (current) {
        current.leases[leaseId] = this.newLease(leaseId, ownerType, timestamp);
        current.lastHeartbeat = timestamp;
        await this.write(document);
        this.log(`Runtime lease acquired: ${current.runtimeId} reused=${current.lifecycleState !== "starting"}.`);
        return { record: structuredClone(current), leaseId, reused: current.lifecycleState !== "starting" };
      }

      const runtimeId = randomUUID();
      const record: RuntimeRecord = {
        ...identity,
        runtimeId,
        ownerPid: process.pid,
        ownerType,
        port: 0,
        url: "",
        createdAt: timestamp,
        startupAt: timestamp,
        lastHeartbeat: timestamp,
        lifecycleState: "starting",
        restartCount: 0,
        leases: { [leaseId]: this.newLease(leaseId, ownerType, timestamp) },
      };
      document.runtimes.push(record);
      await this.write(document);
      this.log(`Runtime lease created: ${runtimeId}.`);
      return { record: structuredClone(record), leaseId, reused: false };
    });
  }

  public async update(runtimeId: string, patch: Partial<RuntimeRecord>): Promise<RuntimeRecord | undefined> {
    return this.withLock(async () => {
      const document = await this.read();
      const record = document.runtimes.find((item) => item.runtimeId === runtimeId);
      if (!record) return undefined;
      Object.assign(record, patch, { lastHeartbeat: now() });
      await this.write(document);
      return structuredClone(record);
    });
  }

  public async heartbeat(runtimeId: string, leaseId: string): Promise<boolean> {
    return this.withLock(async () => {
      const document = await this.read();
      const record = document.runtimes.find((item) => item.runtimeId === runtimeId);
      const lease = record?.leases[leaseId];
      if (!record || !lease) return false;
      const timestamp = now();
      lease.lastHeartbeat = timestamp;
      lease.expiresAt = new Date(Date.now() + this.leaseTtlMs).toISOString();
      record.lastHeartbeat = timestamp;
      await this.write(document);
      return true;
    });
  }

  public async release(runtimeId: string, leaseId: string, reason: string): Promise<RuntimeRelease> {
    return this.withLock(async () => {
      const document = await this.read();
      const index = document.runtimes.findIndex((item) => item.runtimeId === runtimeId);
      if (index < 0) return { lastLease: true };
      const record = document.runtimes[index];
      delete record.leases[leaseId];
      record.lastShutdownReason = reason;
      record.lastHeartbeat = now();
      const lastLease = Object.keys(record.leases).length === 0;
      if (lastLease) record.lifecycleState = "stopping";
      await this.write(document);
      return { record: structuredClone(record), lastLease };
    });
  }

  public async remove(runtimeId: string): Promise<void> {
    await this.withLock(async () => {
      const document = await this.read();
      document.runtimes = document.runtimes.filter((item) => item.runtimeId !== runtimeId);
      await this.write(document);
    });
  }

  public async snapshot(): Promise<RuntimeRecord[]> {
    return (await this.read()).runtimes.map((item) => structuredClone(item));
  }

  private newLease(leaseId: string, ownerType: RuntimeLease["ownerType"], timestamp: string): RuntimeLease {
    return {
      leaseId,
      ownerPid: process.pid,
      ownerType,
      acquiredAt: timestamp,
      lastHeartbeat: timestamp,
      expiresAt: new Date(Date.now() + this.leaseTtlMs).toISOString(),
    };
  }

  private usable(record: RuntimeRecord): boolean {
    const activeLeases = Object.values(record.leases).filter((lease) => Date.parse(lease.expiresAt) > Date.now() && processAlive(lease.ownerPid));
    if (activeLeases.length !== Object.keys(record.leases).length) return false;
    if (record.lifecycleState === "starting") return processAlive(record.ownerPid) || processAlive(record.backendPid);
    return processAlive(record.backendPid) || processAlive(record.servingPid);
  }

  private async read(): Promise<RegistryDocument> {
    try {
      const parsed = JSON.parse(await readFile(this.filePath, "utf8")) as Partial<RegistryDocument>;
      if (parsed.version === 1 && Array.isArray(parsed.runtimes)) return parsed as RegistryDocument;
    } catch { /* absent or interrupted write; recover with a clean document */ }
    return { version: 1, runtimes: [] };
  }

  private async write(document: RegistryDocument): Promise<void> {
    await mkdir(dirname(this.filePath), { recursive: true });
    const temporary = `${this.filePath}.${process.pid}.${randomUUID()}.tmp`;
    await writeFile(temporary, `${JSON.stringify(document, null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
    await rename(temporary, this.filePath);
  }

  private async withLock<T>(operation: () => Promise<T>): Promise<T> {
    await mkdir(dirname(this.filePath), { recursive: true });
    let acquired = false;
    for (let attempt = 0; attempt < 60; attempt += 1) {
      try {
        await mkdir(this.lockPath);
        acquired = true;
        break;
      } catch (error: unknown) {
        if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
        try {
          const age = Date.now() - (await stat(this.lockPath)).mtimeMs;
          if (age > this.leaseTtlMs) await rm(this.lockPath, { recursive: true, force: true });
        } catch { /* another owner is updating the lock */ }
        await new Promise((resolveWait) => setTimeout(resolveWait, 50));
      }
    }
    if (!acquired) throw new Error("Mantis runtime registry lock timed out.");
    try { return await operation(); }
    finally { await rm(this.lockPath, { recursive: true, force: true }); }
  }
}
