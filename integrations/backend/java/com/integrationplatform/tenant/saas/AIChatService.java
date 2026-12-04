package com.integrationplatform.tenant.saas;


import com.fasterxml.jackson.databind.ObjectMapper;
import com.integrationplatform.infra.ai.AIChatResponse;
import com.integrationplatform.saas.service.CloudStorageClientService;
import com.integrationplatform.shared.model.AIChatMessageDTO;
import com.integrationplatform.tenant.config.TenantSelector;
import com.integrationplatform.tenant.dal.repos.*;
import com.integrationplatform.tenant.data.domain.RolePermission;
import com.integrationplatform.tenant.data.domain.Tenant;
import com.integrationplatform.tenant.data.domain.UserAccount;
import com.integrationplatform.tenant.data.model.AICredentialInfo;
import com.integrationplatform.tenant.service.ProjectService;
import com.integrationplatform.utils.CryptUtils;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import static com.integrationplatform.tenant.data.constant.DomainConstant.*;

import org.springframework.beans.factory.annotation.Autowired;
import com.integrationplatform.common.service.AuditLogService;
import com.integrationplatform.shared.constant.AuditLogConstant;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

@Service
public class AIChatService {

    private final TenantRepository tenantRepository;
    private final UserAccountRepository userAccountRepository;
    private final UserRoleMapRepository userRoleMapRepository;
    private final RolesRepository rolesRepository;
    private final RolePermissionRepository rolePermissionRepository;
    private String credentialHeader;

    public AIChatService(@Value("${platform.open-ai.secret-key}") String secretKey,
                         TenantRepository tenantRepository, UserAccountRepository userAccountRepository, UserRoleMapRepository userRoleMapRepository, RolesRepository rolesRepository, RolePermissionRepository rolePermissionRepository) {
        this.tenantRepository = tenantRepository;
        this.userAccountRepository = userAccountRepository;
        this.userRoleMapRepository = userRoleMapRepository;
        this.rolesRepository = rolesRepository;
        this.rolePermissionRepository = rolePermissionRepository;
        this.credentialHeader = secretKey;
    }

    private static final Logger logger = LogManager.getLogger(AIChatService.class);


    public Map<String, String> getAICredential(String objectId) {

        String encryptedCredential = null;
        Map<String, String> response = new HashMap<>();
        try {
            AICredentialInfo tokenInfo = new AICredentialInfo();
            Tenant tenant = tenantRepository.findTenant();

            List<String> roles = new ArrayList<>();
            List<String> rolesPermission = new ArrayList<>();

            tokenInfo.setTenantId(tenant.getTenantid());
            tokenInfo.setUserUid(objectId);
            UserAccount userAccount = userAccountRepository.findByObjectId(objectId);
            roles = userRoleMapRepository.findRoleByUserId(userAccount.getId());
//            final List<UserRoleMap> userRoleMap = userRoleMapRepository.findByUserId(objectId);
            List<RolePermission> rolePermissionList = new ArrayList<>();
            if (!roles.isEmpty()) {
                for (String role : roles) {
//                    roles.add(roleMap.getRoles().getName());
                    Integer roleId = rolesRepository.findByRoleName(role);
                    if (roleId != null) {
                        rolePermissionList.addAll(rolePermissionRepository.getPermissionsByRoleId(roleId));
                    }
                }
            }

            rolesPermission = rolePermissionList.stream()
                    .map(RolePermission::getPermission).toList();
            tokenInfo.setRoles(roles);
            tokenInfo.setRolePermission(rolesPermission);

            String KEY = "2025teNaNtIdDECODE";

            ObjectMapper mapper = new ObjectMapper();
            String json = mapper.writeValueAsString(tokenInfo);

            encryptedCredential = CryptUtils.encrypt(json, KEY);

            response.put("token", encryptedCredential);
            response.put("secretKey", credentialHeader);

        } catch (Exception e) {
            logger.error("Unexpected error occured while getting AI credentials", e.getMessage());
        }

        return response;
    }



}
