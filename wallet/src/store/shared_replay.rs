//! Shared sync keeps one private copy of the changing journals between saves.
//! Network waits never hold the wallet lock or expose an unpublished balance.
use super::*;
use std::mem::swap;

/// Exactly the mutable projection used by V8 replay and direct transaction
/// rollback. Keys, credentials, and unrelated wallet state stay in the store.
pub(super) struct Journals {
    mirror: Poseidon2V8WalletState,
    notes: Vec<crate::private_spend::StoredPrivateSpendNote>,
    asset: asset_spend_store::AssetWalletState,
    recovery: asset_recovery_store::RecoveryWalletState,
    attempts: Vec<private_spend_journal::StoredPrivateAttempt>,
    treasuries: Vec<crate::poseidon2_v8_multisig::StoredV8Treasury>,
    swaps: Vec<htlc_store::StoredHtlcSwap>,
    issued: crate::private_spend::IssuedPrivateSpendAddresses,
    next_index: u32,
}

impl Journals {
    pub(super) fn capture(s: &WalletState) -> Self {
        Self {
            mirror: s.poseidon2_v8.clone(),
            notes: s.private_spend_notes.clone(),
            asset: s.asset_spend.clone(),
            recovery: s.recovery.clone(),
            attempts: s.private_spend_attempts.clone(),
            treasuries: s.poseidon2_v8_treasuries.clone(),
            swaps: s.htlc_swaps.clone(),
            issued: s.private_spend_issued.clone(),
            next_index: s.next_address_index,
        }
    }

    pub(super) fn exchange(&mut self, s: &mut WalletState) {
        swap(&mut self.mirror, &mut s.poseidon2_v8);
        swap(&mut self.notes, &mut s.private_spend_notes);
        swap(&mut self.asset, &mut s.asset_spend);
        swap(&mut self.recovery, &mut s.recovery);
        swap(&mut self.attempts, &mut s.private_spend_attempts);
        swap(&mut self.treasuries, &mut s.poseidon2_v8_treasuries);
        swap(&mut self.swaps, &mut s.htlc_swaps);
        swap(&mut self.issued, &mut s.private_spend_issued);
        swap(&mut self.next_index, &mut s.next_address_index);
    }
}

pub(crate) struct SharedReplay<'a> {
    store: &'a WalletStore,
    generation: u64,
    durable_height: u64,
    target: u64,
    pending: Option<Journals>,
}

/// Take this snapshot before requesting the target from the node. A slower
/// request must not undo a newer sync even if the node still serves that tip.
#[cfg(feature = "rpc-client")]
pub(crate) struct ReplayStart<'a> {
    store: &'a WalletStore,
    generation: u64,
    height: u64,
}

#[cfg(feature = "rpc-client")]
impl WalletStore {
    pub(crate) fn prepare_shared_replay(&self) -> Result<ReplayStart<'_>, WalletError> {
        let state = self.writable_state()?;
        if self.staging_birth || self.staging_replay {
            return Err(WalletError::InvalidState("unexpected shared replay prefix"));
        }
        Ok(ReplayStart {
            store: self,
            generation: self.generation.load(Ordering::Relaxed),
            height: state.poseidon2_v8.tip()?.height,
        })
    }

    #[cfg(test)]
    pub(crate) fn start_shared_replay(&self, target: u64) -> Result<SharedReplay<'_>, WalletError> {
        self.prepare_shared_replay()?
            .pin_target(target, &HashSet::new())
    }
}

#[cfg(feature = "rpc-client")]
impl<'a> ReplayStart<'a> {
    pub(crate) fn pin_target(
        self,
        target: u64,
        nullifiers: &HashSet<[u8; 48]>,
    ) -> Result<SharedReplay<'a>, WalletError> {
        let mut replay = SharedReplay {
            store: self.store,
            generation: self.generation,
            durable_height: self.height,
            target,
            pending: None,
        };
        // Refreshing pending transactions can itself write the wallet. Only
        // accept our own generation change while still holding the state lock.
        let mut state = self.store.writable_state()?;
        replay.check_writer(self.store)?;
        self.store
            .refresh_pending_locked(&mut state, target, nullifiers)?;
        replay.generation = self.store.generation.load(Ordering::Relaxed);
        Ok(replay)
    }
}

impl SharedReplay<'_> {
    #[cfg(feature = "rpc-client")]
    pub(crate) fn target(&self) -> u64 {
        self.target
    }

    #[cfg(feature = "rpc-client")]
    pub(crate) fn durable_height(&self) -> u64 {
        self.durable_height
    }

    #[cfg(feature = "rpc-client")]
    pub(crate) fn detach_to(&mut self, height: u64, hash: [u8; 32]) -> Result<(), WalletError> {
        if self.pending.is_some() || height >= self.durable_height || height > self.target {
            return Err(WalletError::InvalidState("unexpected shared replay prefix"));
        }
        // Keep the writer check, durable rollback and generation refresh under
        // one lock. A competing sync may already have installed a newer fork.
        let mut state = self.store.writable_state()?;
        self.check_writer(self.store)?;
        self.store.rollback_v8_locked(&mut state, height, hash)?;
        self.generation = self.store.generation.load(Ordering::Relaxed);
        self.durable_height = height;
        Ok(())
    }

    // The state mutex serializes these checks with every publication, including
    // writes that leave the block hash unchanged (e.g. issuing an address).
    pub(super) fn check_writer(&self, store: &WalletStore) -> Result<(), WalletError> {
        if !std::ptr::eq(store, self.store)
            || store.generation.load(Ordering::Relaxed) != self.generation
        {
            return Err(WalletError::InvalidState(
                "wallet changed during sync, retry",
            ));
        }
        Ok(())
    }

    pub(super) fn stage<T>(
        &mut self,
        state: &mut WalletState,
        update: impl FnOnce(&mut WalletState) -> Result<T, WalletError>,
    ) -> Result<T, WalletError> {
        // On the first page save an undo copy. On later pages move the
        // candidate into place so the same code can update it without cloning.
        let mut previous = match self.pending.take() {
            Some(mut pending) => {
                pending.exchange(state);
                pending
            }
            None => Journals::capture(state),
        };
        let result = update(state).and_then(|value| {
            let height = state.poseidon2_v8.tip()?.height;
            if height > self.target {
                return Err(WalletError::InvalidState("page past replay target"));
            }
            if height < self.target
                && height.saturating_sub(self.durable_height)
                    >= private_spend_replay::checkpoint_interval(self.durable_height)
            {
                self.store.write_state(state)?;
                self.generation = self.store.generation.load(Ordering::Relaxed);
                self.durable_height = height;
            } else {
                state.validate_private_spend_birthday()?;
                state.validate_solo_binding()?;
                return Ok((value, false));
            }
            Ok((value, true))
        });
        match result {
            Ok((value, true)) => Ok(value),
            Ok((value, false)) => {
                previous.exchange(state);
                self.pending = Some(previous);
                Ok(value)
            }
            Err(error) => {
                previous.exchange(state);
                self.store.mirror_validated.store(false, Ordering::Relaxed);
                self.store.checkpoint.invalidate();
                Err(error)
            }
        }
    }

    #[cfg(feature = "rpc-client")]
    pub(crate) fn finish(mut self, hash: [u8; 32]) -> Result<(), WalletError> {
        let mut state = self.store.writable_state()?;
        self.check_writer(self.store)?;
        let tip = self
            .pending
            .as_ref()
            .map_or(&state.poseidon2_v8, |p| &p.mirror)
            .tip()?;
        if tip.height != self.target || tip.block_hash != hash {
            return Err(WalletError::InvalidState(
                "V8 wallet sync target changed before commit",
            ));
        }
        let cursor = (state.last_synced_height, state.last_synced_block_hash);
        if let Some(pending) = &mut self.pending {
            pending.exchange(&mut state);
        } else if cursor == (self.target, Some(hash))
            && !self.store.unpublished_changes.load(Ordering::Relaxed)
        {
            return Ok(());
        }
        state.last_synced_height = self.target;
        state.last_synced_block_hash = Some(hash);
        if let Err(error) = self.store.write_state(&state) {
            (state.last_synced_height, state.last_synced_block_hash) = cursor;
            if let Some(pending) = &mut self.pending {
                pending.exchange(&mut state);
            }
            self.store.mirror_validated.store(false, Ordering::Relaxed);
            self.store.checkpoint.invalidate();
            return Err(error);
        }
        Ok(())
    }
}
