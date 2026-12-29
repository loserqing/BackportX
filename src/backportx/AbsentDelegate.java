import java.lang.reflect.*;

// Diagnostic only. Use the exact constructor observed in the historical trace.
public final class AbsentDelegate {
    public static void main(String[] args) throws Exception {
        Class<?> child=Class.forName(args[1]);
        Object instance=child.getConstructor(Class.forName(args[5])).newInstance(new Object[]{null});
        Method state=null;
        try { state=Class.forName(args[0]).getDeclaredMethod(args[3]); state.setAccessible(true); }
        catch(NoSuchMethodException legacy) {}
        Method operation=child.getMethod(args[2]);
        for(int attempt=0; attempt<2; attempt++) {
            String outcome="normal";
            try { operation.invoke(instance); }
            catch(InvocationTargetException exc) {
                if(!(exc.getCause() instanceof NullPointerException)) throw exc;
                outcome="null_dereference";
            }
            System.out.println(outcome+" "+(state==null?"absent":state.invoke(instance)));
        }
    }
}
