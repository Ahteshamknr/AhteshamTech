import {
  ProjectConfig,
  SculptureComponent,
  ShadowSimulationResult,
  TargetShadowMap,
} from '@/types/shadowforge';
import { generateShadowSculpture } from '@/engine/inverseShadowEngine';
import { runShadowOptimization } from '@/engine/optimizer';
import { simulateProjectedShadow } from '@/engine/raySimulator';

export type WorkerRequest =
  | {
      type: 'GENERATE_AND_SIMULATE';
      requestId: number;
      target: TargetShadowMap;
      config: ProjectConfig;
    }
  | {
      type: 'SIMULATE_ONLY';
      requestId: number;
      components: SculptureComponent[];
      targetMask: Uint8Array;
      width: number;
      height: number;
      config: ProjectConfig;
    }
  | {
      type: 'OPTIMIZE';
      requestId: number;
      target: TargetShadowMap;
      config: ProjectConfig;
      components: SculptureComponent[];
      simulation: ShadowSimulationResult;
      maxIterations: number;
    };

self.onmessage = (e: MessageEvent<WorkerRequest>) => {
  const msg = e.data;
  try {
    if (msg.type === 'GENERATE_AND_SIMULATE') {
      const { components, assemblySteps } = generateShadowSculpture(msg.target, msg.config);
      const simulation = simulateProjectedShadow(
        components,
        msg.target.mask,
        msg.target.width,
        msg.target.height,
        msg.config.light,
        msg.config.projection,
        msg.config.dimensions
      );
      self.postMessage({
        type: 'GENERATED',
        requestId: msg.requestId,
        components,
        assemblySteps,
        simulation,
      });
    } else if (msg.type === 'SIMULATE_ONLY') {
      const simulation = simulateProjectedShadow(
        msg.components,
        msg.targetMask,
        msg.width,
        msg.height,
        msg.config.light,
        msg.config.projection,
        msg.config.dimensions
      );
      self.postMessage({
        type: 'SIMULATED',
        requestId: msg.requestId,
        simulation,
      });
    } else if (msg.type === 'OPTIMIZE') {
      const result = runShadowOptimization(
        msg.target,
        msg.config,
        msg.components,
        msg.simulation,
        msg.maxIterations,
        progress => {
          self.postMessage({
            type: 'OPTIMIZE_PROGRESS',
            requestId: msg.requestId,
            progress,
          });
        }
      );
      self.postMessage({
        type: 'OPTIMIZED',
        requestId: msg.requestId,
        result,
      });
    }
  } catch (err) {
    self.postMessage({
      type: 'ERROR',
      requestId: msg.requestId,
      message: err instanceof Error ? err.message : String(err),
    });
  }
};
