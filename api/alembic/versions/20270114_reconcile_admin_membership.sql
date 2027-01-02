-- People who require review before the organization migration.
SELECT u.id FROM users u
WHERE u.organization_id IS NULL AND NOT u.is_system
  AND u.identity_kind IS NULL
  AND (u.is_external OR u.base_role_id IS DISTINCT FROM '00000000-0000-0000-0000-000000000006'::uuid
    OR EXISTS (SELECT 1 FROM identity_provider_users ipu WHERE ipu.user_id = u.id)
    OR EXISTS (SELECT 1 FROM user_roles other WHERE other.user_id = u.id
               AND other.role_id <> '00000000-0000-0000-0000-000000000005'::uuid
               -- The original admin conversion also assigned Secrets Reader.
               -- Its three fixed boundaries do not depend on the home org.
               AND NOT (
                 other.role_id = '00000000-0000-0000-0000-000000000008'::uuid
                 AND other.assigned_by = 'migration:20261003_r3_operator_secrets'
                 AND other.identity_provider_id IS NULL
                 AND (SELECT count(*) FROM user_role_boundaries fixed
                      WHERE fixed.user_id = u.id AND fixed.role_id = other.role_id) = 3
                 AND (SELECT count(*) FROM user_role_boundaries fixed
                      WHERE fixed.user_id = u.id AND fixed.role_id = other.role_id
                      AND (fixed.kind IN ('platform', 'managed_organizations')
                        OR (fixed.kind = 'organization'
                          AND fixed.organization_id = '00000000-0000-0000-0000-000000000002'::uuid))) = 3
               ))
    OR NOT EXISTS (
    SELECT 1 FROM user_roles ur
    JOIN user_role_boundaries b ON b.user_id = ur.user_id AND b.role_id = ur.role_id
    JOIN role_permissions rp ON rp.role_id = ur.role_id AND rp.permission = '*'
    WHERE ur.user_id = u.id
      AND ur.role_id = '00000000-0000-0000-0000-000000000005'::uuid
      AND ur.identity_provider_id IS NULL
      AND b.kind = 'platform'
  ))
