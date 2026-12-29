package backportx.fixture;

import java.lang.reflect.*;
import java.util.*;

/**
 * A local, test-only value copy. Reconstruct one path to a scalar leaf twice:
 * once unchanged and once with the scalar perturbed. No writes to input objects.
 */
public final class ValueProbe {
    private static final int MAX_DEPTH = 5;
    private static final int MAX_WIDTH = 128;
    private static final Object SKIP = new Object();
    private final boolean alter;
    private int remaining = 256;
    private static boolean announced;

    private ValueProbe(boolean alter) { this.alter = alter; }

    @SuppressWarnings("unchecked")
    public static <T> T copy(T value, Class<?> declared, boolean alter) {
        if (value == null) return value;
        try {
            Object result = new ValueProbe(alter).visit(value, 0);
            if (result != SKIP && declared.isInstance(result)) {
                if (!announced) {
                    announced = true;
                    System.err.println("BackportX-ValueProbe " + (alter ? "alter" : "control"));
                }
                return (T) result;
            }
        } catch (ReflectiveOperationException | RuntimeException ex) {
            // A failed reconstruction cannot establish a passing contract.
            System.err.println("BackportX-ValueProbe unsupported");
        }
        return value;
    }

    private Object visit(Object x, int depth) throws ReflectiveOperationException {
        if (x == null || depth > MAX_DEPTH || --remaining < 0) return SKIP;
        if (x instanceof String v) return alter ? v + "__bx_check__" : v;
        if (x instanceof Boolean v) return alter ? !v : v;
        if (x instanceof Character v) return alter ? (char)(v ^ 1) : v;
        if (x instanceof Integer v) return alter ? v ^ 1 : v;
        if (x instanceof Long v) return alter ? v ^ 1L : v;
        if (x instanceof Byte v) return alter ? (byte)(v ^ 1) : v;
        if (x instanceof Short v) return alter ? (short)(v ^ 1) : v;
        if (x instanceof Float v && Float.isFinite(v)) return alter ? v + 1f : v;
        if (x instanceof Double v && Double.isFinite(v)) return alter ? v + 1d : v;
        if (x instanceof Optional<?> opt) {
            Object child = visit(opt.orElse(null), depth + 1);
            return child == SKIP ? SKIP : Optional.of(child);
        }
        Class<?> type = x.getClass();
        if (type.isArray()) {
            int n = Array.getLength(x);
            if (n > MAX_WIDTH) return SKIP;
            for (int i=0; i<n; i++) {
                Object child = visit(Array.get(x,i),depth+1);
                if (child == SKIP) continue;
                Object out = Array.newInstance(type.getComponentType(),n);
                System.arraycopy(x,0,out,0,n);
                Array.set(out,i,child);
                return out;
            }
            return SKIP;
        }
        // Only copy standard JDK containers. Avoid iterating application-defined
        // lazy collections or using a custom collection's mutation methods.
        if (type.getClassLoader()==null && x instanceof List<?> list) {
            if (list.size() > MAX_WIDTH) return SKIP;
            for (int i=0; i<list.size(); i++) {
                Object child = visit(list.get(i),depth+1);
                if (child == SKIP) continue;
                List<Object> out = new ArrayList<>(list);
                out.set(i,child);
                return out;
            }
            return SKIP;
        }
        if (type.getClassLoader()==null && x instanceof Map<?,?> map) {
            if (map.size() > MAX_WIDTH) return SKIP;
            for (Map.Entry<?,?> e : map.entrySet()) {
                Object child = visit(e.getValue(),depth+1);
                if (child == SKIP) continue;
                Map<Object,Object> out = new LinkedHashMap<>(map);
                out.put(e.getKey(),child);
                return out;
            }
            return SKIP;
        }
        if (!Modifier.isPublic(type.getModifiers()) || type.isEnum() || type.getClassLoader()==null) return SKIP;
        if (type.isRecord()) {
            RecordComponent[] components = type.getRecordComponents();
            if (components.length > MAX_WIDTH) return SKIP;
            Class<?>[] types = new Class<?>[components.length];
            Object[] args = new Object[components.length];
            for (int i=0; i<components.length; i++) {
                types[i] = components[i].getType();
                args[i] = components[i].getAccessor().invoke(x);
            }
            return rebuild(type.getConstructor(types),args,depth);
        }
        // Conservative value-class convention: a single public constructor
        // whose named parameters exactly cover the public final instance fields.
        Constructor<?>[] ctors = type.getConstructors();
        if (ctors.length != 1 || type.getSuperclass()!=Object.class) return SKIP;
        Constructor<?> ctor = ctors[0];
        Parameter[] params = ctor.getParameters();
        if (params.length==0 || params.length>MAX_WIDTH) return SKIP;
        Map<String,Field> byName = new HashMap<>();
        for (Field f : type.getDeclaredFields()) {
            int flags=f.getModifiers();
            if (Modifier.isStatic(flags)) continue;
            if (!Modifier.isPublic(flags) || !Modifier.isFinal(flags)) return SKIP;
            byName.put(f.getName(),f);
        }
        if (byName.size()!=params.length) return SKIP;
        Object[] args=new Object[params.length];
        for (int i=0;i<params.length;i++) {
            Parameter p=params[i];
            Field f=byName.remove(p.getName());
            if (!p.isNamePresent() || f==null || p.getType()!=f.getType()) return SKIP;
            args[i]=f.get(x);
        }
        return rebuild(ctor,args,depth);
    }

    private Object rebuild(Constructor<?> ctor,Object[] args,int depth) throws ReflectiveOperationException {
        for (int i=0;i<args.length;i++) {
            Object child=visit(args[i],depth+1);
            if (child==SKIP) continue;
            args[i]=child;
            return ctor.newInstance(args);
        }
        return SKIP;
    }
}
