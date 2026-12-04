package com.integrationplatform.infra.ai;

import java.util.Map;

public abstract class AIChatClient {

    public abstract void initialize(Map<String, Object> connectionInfo);
    public abstract AIChatResponse askQuestion(String question, String context);
}
