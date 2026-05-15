package io.flowmap.agent;

import net.bytebuddy.agent.builder.AgentBuilder;
import net.bytebuddy.asm.Advice;
import net.bytebuddy.matcher.ElementMatchers;
import net.bytebuddy.utility.JavaModule;

import java.io.File;
import java.lang.instrument.Instrumentation;
import java.nio.file.Files;

public class FlowMapAgent {

    public static void premain(String args, Instrumentation inst) {
        System.out.println("[FlowMap] agent starting, reporting to " +
                System.getProperty("flowmap.endpoint", "http://localhost:4000/v1/agent-trace"));

        File tempDir;
        try {
            tempDir = Files.createTempDirectory("flowmap-bootstrap").toFile();
            tempDir.deleteOnExit();
        } catch (Exception e) {
            throw new RuntimeException("[FlowMap] could not create temp dir", e);
        }

        new AgentBuilder.Default()
                // Inject our helper classes into the bootstrap classloader so that
                // inlined @Advice bytecode (running in the app classloader) can access them.
                .with(new AgentBuilder.InjectionStrategy.UsingInstrumentation(inst, tempDir))

                // Instrument HttpServlet.service(HttpServletRequest, HttpServletResponse)
                // to bracket each HTTP request with a RequestContext.
                .type(ElementMatchers.named("javax.servlet.http.HttpServlet")
                        .or(ElementMatchers.named("jakarta.servlet.http.HttpServlet")))
                .transform((builder, typeDescription, classLoader, module, domain) ->
                        builder.visit(Advice.to(HttpInterceptor.class)
                                .on(ElementMatchers.named("service")
                                        .and(ElementMatchers.takesArguments(2))))
                )

                // Instrument all Spring @Service impl classes
                .type(ElementMatchers.nameMatches(".*\\.service\\.impl\\.[A-Z].*Impl")
                        .or(ElementMatchers.isAnnotatedWith(
                                ElementMatchers.named("org.springframework.stereotype.Service"))))
                .transform((builder, typeDescription, classLoader, module, domain) ->
                        builder.visit(Advice.to(ServiceInterceptor.class)
                                .on(ElementMatchers.isPublic()
                                        .and(ElementMatchers.not(ElementMatchers.isStatic()))
                                        .and(ElementMatchers.not(ElementMatchers.isConstructor()))
                                        .and(ElementMatchers.not(ElementMatchers.nameStartsWith("get")
                                                .and(ElementMatchers.takesNoArguments())))
                                ))
                )

                .with(new AgentBuilder.Listener.Adapter() {
                    @Override
                    public void onError(String typeName, ClassLoader classLoader,
                                        JavaModule module, boolean loaded, Throwable throwable) {
                        System.err.println("[FlowMap] instrument error " + typeName + ": " + throwable.getMessage());
                    }
                })
                .with(AgentBuilder.RedefinitionStrategy.RETRANSFORMATION)
                .installOn(inst);

        System.out.println("[FlowMap] agent installed");
    }
}
