package com.integrationplatform.infra.ai;

import java.util.ArrayList;
import java.util.List;

public class AIChatResponse {
    private List<String> result = new ArrayList<>();
    private int inputToken;
    private int responseToken;

    public List<String> getResult() {
        return result;
    }

    public void setResult(List<String> result) {
        this.result = result;
    }

    public int getInputToken() {
        return inputToken;
    }

    public void setInputToken(int inputToken) {
        this.inputToken = inputToken;
    }

    public int getResponseToken() {
        return responseToken;
    }

    public void setResponseToken(int responseToken) {
        this.responseToken = responseToken;
    }

    public void addResult(String msg){
        this.result.add(msg);
    }

    @Override
    public String toString(){
        StringBuilder sb= new StringBuilder();
        result.stream().forEach(t -> sb.append(t + "\n"));
        sb.append(String.format("Input Token [%d], Response Token [%d]", inputToken, responseToken));
        return sb.toString();
    }
}
