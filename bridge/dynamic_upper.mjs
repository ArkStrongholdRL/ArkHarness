import { isDeepStrictEqual } from 'node:util';
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { toViews } from './screen.mjs';

const CONTRACT_FIELDS = [
  'dataId', 'version', 'dim', 'actions', 'blocks', 'ids', 'vocab', 'act',
  'dynamicUpper', 'bonds', 'kinds', 'limits', 'v8', 'upperEquip', 'commandActions',
];

// Only a trailing command head can be dropped. All observation fields and every
// action offset used by the R4 checkpoint still have to match the native spec.
function validateContract(spec, contract) {
  const head = spec.commandActions;
  let view = spec;
  if (!contract.commandActions && head && head.action0 === contract.actions
      && head.count === 74 && spec.actions === head.action0 + head.count) {
    view = { ...spec, actions: head.action0, commandActions: contract.commandActions };
  }
  const differences = CONTRACT_FIELDS.filter((key) => !isDeepStrictEqual(view[key], contract[key]));
  if (differences.length) {
    throw new Error(`Dynamic checkpoint mismatch (engine ${spec.actions}, policy ${contract.actions}): ${differences.join(', ')}`);
  }
}

export async function loadDynamicUpper(enginePath) {
  const load = (name) => import(pathToFileURL(resolve(enginePath, 'tools/rl', name)).href);
  const [{ Encoder, ACT, REWARDS }, plans, { SPEnv }, { isUpperEquipment }] = await Promise.all([
    load('spec.mjs'), load('dynamic_plan.mjs'), load('env.mjs'), load('upper_equip.mjs'),
  ]);
  const commands = existsSync(resolve(enginePath, 'tools/rl/command_actions.mjs'))
    ? await load('command_actions.mjs') : null;
  const bands = commands ? await load('../../server/match/bandCommands.js') : null;
  function syncPlan(m, ps, plan) {
    m.policyPlan = plan ?? null;
    ps._upperPrimary = plan?.P ?? null;
  }

  function validate(gd, contract) {
    const options = plans.planOptions({
      dynamic: true, assign: 'order', order: contract.dynamicUpper.order,
      switch: false, roster: false, secondary: 'paired',
    });
    const encoder = new Encoder(gd, { version: 3, v8: true, upperEquip: true });
    const env = Object.assign(Object.create(SPEnv.prototype), { encoder, natPlan: options });
    const spec = plans.planSpec(encoder, options, env._planWidth());
    // SPEnv appends command slots after planSpec, outside the base encoder.
    if (commands && !spec.commandActions) {
      spec.commandActions = { version: commands.COMMAND_ACTIONS_VERSION,
        action0: spec.actions, count: commands.COMMAND_ACTION_COUNT };
      spec.actions += commands.COMMAND_ACTION_COUNT;
    }
    validateContract(spec, contract);
    return { encoder, env, spec, options };
  }

  function encode(m, ps, state, ctx, contract) {
    const { encoder, env, spec, options } = validate(m.gd, contract);
    const lifted = Boolean(contract.commandActions);
    if (lifted) {
      ps._modelCommands = true;
      bands.syncCommand(ps);
    }
    const { pub, own } = toViews(state, m.gd);
    for (const piece of [...own.hand, ...own.temp, ...own.board]) {
      if (piece?.items) piece.items = piece.items.map((id) => typeof id === 'string' ? { id } : id);
    }
    const owned = Encoder.owned(own);
    const rosterKnown = m.gd.isSolo || Array.isArray(pub.drawnDisabledBonds);
    const candidates = rosterKnown
      ? plans.bondCandidates(m, ps, own, owned, spec.dynamicUpper.bonds, options.primaryPool)
      : [];
    const initialized = rosterKnown && ctx.planReady && plans.primaryPlanReady(m, own.bandId);
    const tracked = state.self.policyPlan?.P;
    let primary = null;
    if (initialized && lifted) {
      // Runtime priorities are independent of the checkpoint's training metadata.
      const order = state.config.primaryOrder ?? options.order;
      primary = order.find(id => candidates.some(c => c.id === id && c.playable));
    }
    if (initialized && !primary && !(lifted && m.gd.isSolo)) {
      primary = plans.availablePrimaryBonds(m, ps.gd, [tracked]).has(tracked)
        ? tracked : plans.openPrimary(candidates, options);
    }
    if (lifted && m.gd.isSolo && (!primary || own.bandId !== 'band_bonus')) {
      throw new Error('Lifted requires Fuzou and a playable primary plan');
    }
    const policyPlan = initialized ? plans.currentPlan(m, ps, primary, owned, options.secondary) : null;
    syncPlan(m, ps, policyPlan);

    const obs = new Float32Array(spec.dim);
    const mask = new Uint8Array(spec.actions);
    const rewardOnly = ctx.kind === 'reward' || ctx.kind === 'personal';
    const sel = ctx.selectedUid == null ? -1 : owned.findIndex((p) => p?.uid === ctx.selectedUid);
    if (ctx.kind === 'target' && sel < 0) throw new Error('Selected equipment UID is missing');
    const publicView = m.publicView, privateView = ps.privateView;
    try {
      m.publicView = () => pub;
      ps.privateView = () => own;
      encoder.encode(m, ps, {
        ...ctx, kind: rewardOnly ? 'prep' : ctx.kind, rewardOnly,
        plan: policyPlan, newUids: new Set(ctx.newUids), soldBases: new Set(ctx.soldBases),
        upperChoices: true, sel,
      }, obs, mask);
    } finally {
      m.publicView = publicView;
      ps.privateView = privateView;
    }
    if (policyPlan) env._planObs(own.bonds, policyPlan, obs, spec.blocks.plan.offset);
    if (lifted && m.gd.isSolo) {
      const offset = spec.blocks.plan.offset;
      const primaryIndex = spec.bonds.indexOf(primary);
      if (obs[spec.blocks.global.offset + 26] !== 4 || primaryIndex < 0
          || obs[offset + 1 + primaryIndex] !== 1) {
        throw new Error('Lifted commander or primary plan differs from its training features');
      }
    }
    plans.writePlanCandidates(spec, candidates, policyPlan, m.round, null, false, obs, mask);
    plans.writeOwned(spec, ps, own, owned, policyPlan, obs, options.primaryPool);
    if (ctx.kind === 'prep') {
      plans.maskPrimarySales(ps, owned, policyPlan?.P, mask);
      if (lifted && (ctx.actions ?? 0) + 1 < encoder.maxActions) {
        commands.writeCommandMask(ps, owned, mask, spec.commandActions.action0);
      }
      if (mask.subarray(ACT.PERSONAL, ACT.CARD).some(Boolean)
          || mask.subarray(ACT.REWARD, ACT.REWARD + REWARDS).some(
            (legal, i) => legal && !own.shop.rewardOffer?.slots[i]?.price
          )) mask[ACT.END] = 0;
    }
    // Keep the engine's command mask for Lifted. R4's network has no command head.
    const policyMask = mask.subarray(0, contract.actions);
    return { obs: Array.from(obs), mask: Array.from(policyMask), ownedUids: owned.map((p) => p?.uid ?? null), policyPlan };
  }
  return { validate, encode, syncPlan, isUpperEquipment };
}
