//! Install-on-demand MCP servers, driven by the server-side catalog.
//!
//! The catalog and authorization live on the server; stdio MCP servers run on
//! this machine so they can reach workspace files. HTTP MCP servers stay on the
//! cloud side and are surfaced through cloud tools.

use std::collections::HashMap;
use std::fmt;
use std::sync::Arc;

use adk_tool::mcp::{McpServerConfig, McpServerManager};
use serde_json::json;

use crate::control::CatalogResponse;

pub struct McpRegistry {
    manager: Arc<McpServerManager>,
}

impl fmt::Debug for McpRegistry {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("McpRegistry").finish_non_exhaustive()
    }
}

impl McpRegistry {
    pub fn new() -> Self {
        let manager = Arc::new(
            McpServerManager::new(HashMap::new()).with_name("agenticos_catalog_mcp"),
        );
        Self { manager }
    }

    pub fn manager(&self) -> Arc<McpServerManager> {
        self.manager.clone()
    }

    /// Reconcile locally installed stdio MCP servers with the cloud catalog.
    /// Only entries the user's role can install are ever started.
    /// Returns ``true`` when the local MCP configuration changed.
    pub async fn sync_from_catalog(&self, catalog: &CatalogResponse) -> Result<bool, String> {
        let current = self.manager.all_configs().await;
        if !catalog.can_install_mcp {
            if current.is_empty() {
                return Ok(false);
            }
            for id in current.into_keys() {
                self.manager
                    .remove_server(&id)
                    .await
                    .map_err(|e| format!("remove mcp {id}: {e}"))?;
            }
            return Ok(true);
        }

        let desired: HashMap<String, McpServerConfig> = catalog
            .mcp_servers
            .iter()
            .filter(|item| {
                item.runtime == "local"
                    && item.transport == "stdio"
                    && catalog.installed_mcp.contains(&item.id)
            })
            .filter_map(|item| {
                let command = item.command.clone()?;
                Some((
                    item.name.clone(),
                    McpServerConfig {
                        command,
                        args: item.args.clone(),
                        ..Default::default()
                    },
                ))
            })
            .collect();

        let mut changed = false;
        for id in current.into_keys() {
            if !desired.contains_key(&id) {
                self.manager
                    .remove_server(&id)
                    .await
                    .map_err(|e| format!("remove mcp {id}: {e}"))?;
                changed = true;
            }
        }
        for (id, config) in desired {
            if self.manager.all_configs().await.contains_key(&id) {
                self.manager
                    .update_server(&id, config)
                    .await
                    .map_err(|e| format!("update mcp {id}: {e}"))?;
            } else {
                self.manager
                    .add_server(id.clone(), config)
                    .await
                    .map_err(|e| format!("add mcp {id}: {e}"))?;
            }
            self.manager
                .enable_server(&id)
                .await
                .map_err(|e| format!("enable mcp {id}: {e}"))?;
            changed = true;
        }
        Ok(changed)
    }

    pub async fn snapshot(&self) -> serde_json::Value {
        let configs = self.manager.all_configs().await;
        json!({ "servers": configs.keys().collect::<Vec<_>>() })
    }
}

impl Default for McpRegistry {
    fn default() -> Self {
        Self::new()
    }
}
