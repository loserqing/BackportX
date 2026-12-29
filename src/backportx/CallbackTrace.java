import java.lang.reflect.*;
import java.util.*;
import net.bytebuddy.ByteBuddy;
import net.bytebuddy.implementation.InvocationHandlerAdapter;
import net.bytebuddy.implementation.StubMethod;
import static net.bytebuddy.matcher.ElementMatchers.*;

// Trace a one-delegate constructor against two external subclasses. No test framework or agent.
public final class CallbackTrace {
    static int calls, hooks;
    static boolean fail;
    static Exception fault;

    static String state(Object o, Method m) throws Exception {
        return m == null ? "absent" : m.invoke(o).toString();
    }
    static String invoke(Object o, Method m) throws Exception {
        try { m.invoke(o); return "normal"; }
        catch (InvocationTargetException e) {
            if(e.getCause()!=fault) throw e;
            return "same";
        }
    }
    public static void main(String[] a) throws Exception {
        Class<?> parent=Class.forName(a[0]), child=Class.forName(a[1]);
        Method op=child.getMethod(a[2]);
        Method getter=null;
        try { getter=parent.getDeclaredMethod(a[3]); getter.setAccessible(true); }
        catch(NoSuchMethodException absent) { /* legacy */ }
        Method[] hooksAvailable=Arrays.stream(parent.getDeclaredMethods())
            .filter(m->m.getName().equals(a[4]) && m.getParameterCount()==1 && m.getReturnType()==void.class)
            .toArray(Method[]::new);
        if(hooksAvailable.length!=1) throw new IllegalArgumentException("ambiguous callback");
        Method hook=hooksAvailable[0];
        Class<?> ex=hook.getParameterTypes()[0];
        if(!Exception.class.isAssignableFrom(ex) || Modifier.isFinal(hook.getModifiers()) ||
           !(Modifier.isPublic(hook.getModifiers()) || Modifier.isProtected(hook.getModifiers())))
            throw new IllegalArgumentException("unsupported hook");
        List<Class<?>> types=new ArrayList<>();
        for(var c:child.getConstructors()) if(c.getParameterCount()==1) {
            Class<?> t=c.getParameterTypes()[0];
            if(!a[5].equals("-") && !t.getName().equals(a[5]))continue;
            try {
                Method m=t.getMethod(a[2]);
                if(m.getReturnType()==void.class && Arrays.stream(m.getExceptionTypes()).anyMatch(x->x.isAssignableFrom(ex)))types.add(t);
            } catch(NoSuchMethodException ignored) {}
        }
        if(types.size()!=1)throw new IllegalArgumentException("ambiguous delegate");
        Class<?> type=types.get(0);
        var loader=CallbackTrace.class.getClassLoader();
        Class<?> stub=new ByteBuddy().subclass(type).method(isAbstract()).intercept(StubMethod.INSTANCE)
            .method(is(type.getMethod(a[2]))).intercept(InvocationHandlerAdapter.of((obj,m,args)->{
                calls++; if(fail)throw fault; return null;
            })).make().load(loader).getLoaded();
        for(String mode:List.of("default","consume","rethrow")) {
            Class<?> receiver=mode.equals("default") ? child : new ByteBuddy().subclass(child)
                .method(is(hook)).intercept(InvocationHandlerAdapter.of((obj,m,args)->{
                    if(args[0]!=fault)throw new AssertionError("different callback argument");
                    hooks++; if(mode.equals("rethrow"))throw fault; return null;
                })).make().load(loader).getLoaded();
            for(boolean throwing:List.of(false,true)) {
                fault=(Exception)ex.getConstructor().newInstance();
                calls=hooks=0; fail=throwing;
                Object o=receiver.getConstructor(type).newInstance(stub.getConstructor().newInstance());
                String start=state(o,getter), first=invoke(o,op), mid=state(o,getter);
                int attempts=calls, callbacks=hooks;
                fail=false;
                String retry=invoke(o,op);
                System.out.println(String.join("\t","TRACE",type.getName(),mode+"-"+throwing,
                    start,first,mid,""+attempts,""+callbacks,retry,state(o,getter),""+calls,""+hooks));
            }
        }
    }
}
