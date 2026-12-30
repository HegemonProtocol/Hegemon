//! # Hegemon Node Library
//!
//! This crate provides the native Hegemon blockchain node implementation.
//!
//! ## Building
//!
//! Build the node with:
//! ```bash
//! cargo build -p hegemon-node --release
//! ```
//!
//! ## Running
//!
//! ```bash
//! ./target/release/hegemon-node --dev
//! ```

/// Candidate package label, independent of network and proof identity.
pub const NODE_VERSION: &str = "0.12.6-rc.2";

pub mod chain_spec;
pub mod config;
pub mod error;
pub mod miner;
pub mod native;
pub mod telemetry;
pub mod transaction;
